"""What the market looked like every three hours, kept for a GoldSeeker that was closed at the time.

Runs in the free GitHub Actions of the public page's repository, whether the owner's computer and phone are on or not.
When one of them opens, it does the rounds of research that it missed, each on the data of its own hour
(backend/app/services/missed.py). Here nothing is decided: only public, impersonal data is written down, the same
for everybody. No key, nothing of the owner: neither the platform nor the coins of anyone are known here, so every
platform's list and every coin of the market's list is kept.

A round belongs to a slot of three hours (00, 03, … UTC) and is written once. GitHub starts late and skips more often than
not, so two schedules ask several times an hour: the first run that finds the slot empty fills it, and one that finds it
full, or has just filled it, stays for the next slot when that is near (rounds.sh).

Somebody outside GitHub starts a run a little before each slot (the owner's assistant). Only when nobody has done so for
AWAY do the runs look after themselves: one stays until the next slot, however far, and starts the one after it.

    python rounds.py <folder>           writes the round, if it is not there
    python rounds.py --wait             prints for how many seconds it is worth waiting for the next one
    python rounds.py --next             starts the next run, when nobody outside does
"""

from __future__ import annotations

import gzip
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import mirror

FORMAT = 1
EVERY = timedelta(hours=3)
KEEP = timedelta(days=8)
NEAR = timedelta(minutes=85)  # the next slot: a run that waits longer would hold a machine for nothing
SETTLED = timedelta(minutes=2)  # into the slot, when the candles that ended with the last one are whole
AFTER_ANOTHER = timedelta(minutes=4)  # what a run needs to write a round
AWAY = timedelta(hours=6, minutes=30)  # nobody outside started a run: two of their times passed
AGAIN = timedelta(hours=1)  # two runs that started each other are never nearer than this, whatever goes wrong
OURS = ("rounds.yml", "mirror.yml")
COINS = 250  # as many as a scan looks at
BINANCE = "https://data-api.binance.vision"
MARKETS = "https://api.coingecko.com/api/v3"
QUOTES = ("USDT", "USDC", "FDUSD", "EUR")  # in the order of preference of a scan (research.PAIR_QUOTES)
LISTED = {"EUR", "USDT", "USDC", "USD", "BTC", "FDUSD"}
# (interval, its length, how many of them: what a scan reads, and what passes until the oldest round is dropped)
CANDLES = (("1d", timedelta(days=1), 365 + 10), ("4h", timedelta(hours=4), 200 + 54))
KRAKEN = "https://api.kraken.com/0/public"
OF_KRAKEN = "KRAKEN:"  # before the name of a pair of its own, as in the app (providers/kraken.py)
KRAKEN_QUOTES = ("USD", "USDT", "USDC", "EUR")
KRAKEN_NAMES = {"XBT": "BTC", "XXBT": "BTC", "XDG": "DOGE", "XXDG": "DOGE"}
CRYPTO_COM = "https://api.crypto.com/exchange/v1/public"
OF_CRYPTO_COM = "CRYPTOCOM:"  # before the name of a coin: its daily closes there, which confirm the ones of Binance
CLOSES = 300  # days, as in the app (listings.CryptoCom.daily_closes)
TRADED = 5_000_000  # euro a day: with less, a scan does not look at the coin (FilterConfig)
ENOUGH = 200  # days: with fewer on Binance, a scan reads the coin from Kraken
FIELDS = (0, 1, 2, 3, 4, 5, 7, 8, 10)  # of a candle: when it opened, its prices, volumes, trades, taker volume
OF_A_COIN = (
    "id", "symbol", "name", "current_price", "market_cap", "market_cap_rank", "total_volume", "circulating_supply", "total_supply",
    "max_supply", "ath_change_percentage", "last_updated", "price_change_percentage_24h_in_currency",
    "price_change_percentage_7d_in_currency", "price_change_percentage_30d_in_currency", "sparkline_in_7d",
)  # fmt: skip


def ask(url: str, patience: int = 4, head: dict[str, str] | None = None) -> Any:
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (compatible; public-mirror)", "Accept": "application/json", **(head or {})})
    for n in range(patience):
        try:
            with urllib.request.urlopen(request, timeout=40) as r:
                return json.loads(mirror.whole(r, 40_000_000))
        except urllib.error.HTTPError as e:
            if e.code < 500 and e.code not in (418, 429) or n == patience - 1:
                raise
            time.sleep(25 * (n + 1) if e.code in (418, 429) else 3)
        except OSError:
            if n == patience - 1:
                raise
            time.sleep(3)
    raise AssertionError


def some(row: dict[str, Any], names: tuple[str, ...]) -> dict[str, Any]:
    return {k: row[k] for k in names if k in row}


def rounded(v: Any) -> Any:
    return float(f"{v:.6g}") if isinstance(v, float) else v


def coins() -> list[dict[str, Any]]:
    q = {"vs_currency": "eur", "order": "market_cap_desc", "per_page": COINS, "page": 1, "price_change_percentage": "24h,7d,30d", "sparkline": "true"}
    out = []
    for c in ask(f"{MARKETS}/coins/markets?{urllib.parse.urlencode(q)}"):
        kept = some(c, OF_A_COIN)
        week = (c.get("sparkline_in_7d") or {}).get("price") or []
        kept["sparkline_in_7d"] = {"price": [rounded(v) for v in week[::-4][::-1]]}  # the app draws 42 of its 168 hours
        out.append(kept)
    if len(out) < COINS // 2:
        raise ValueError(f"only {len(out)} coins")
    return out


def lists() -> dict[str, Any]:
    """The coins of each platform, in the form of its own answer. One that does not answer is left out."""
    out: dict[str, Any] = {}

    def kraken() -> Any:
        found = ask("https://api.kraken.com/0/public/AssetPairs", 2)["result"]
        return {"result": {k: some(p, ("status", "wsname", "base", "quote")) for k, p in found.items()}}

    def crypto_com() -> Any:
        found = ask(f"{CRYPTO_COM}/get-instruments", 2)["result"]["data"]
        return {"result": {"data": [some(i, ("inst_type", "tradable", "base_ccy", "quote_ccy")) for i in found if i.get("inst_type") in ("CCY_PAIR", "SPOT")]}}

    def revolut_x() -> Any:
        found = ask("https://revx.revolut.com/api/1.0/public/tickers?region=EEA", 2)["data"]
        return {"data": [some(t, ("symbol", "region")) for t in found]}

    for read in (kraken, crypto_com, revolut_x):
        try:
            out[read.__name__] = read()
        except Exception as e:  # noqa: BLE001 - one platform must not stop the others
            print(f"{read.__name__}: {type(e).__name__} {e}")
    return out


def news() -> dict[str, str]:
    out = {}
    for url, hours in mirror.SOURCES.items():
        if hours == mirror.NEWS:
            try:
                out[url] = mirror.headlines(mirror.read(url)[0]).decode()
            except Exception as e:  # noqa: BLE001
                print(f"{url}: {type(e).__name__} {e}")
    return out


def best_pairs(info: list[dict[str, Any]]) -> dict[str, str]:
    """The pair of each coin that a scan would read (research._best_pairs)."""
    best: dict[str, tuple[int, str]] = {}
    for p in info:
        if p["status"] == "TRADING" and p["quoteAsset"] in QUOTES:
            mine = (QUOTES.index(p["quoteAsset"]), p["symbol"])
            if p["baseAsset"] not in best or mine[0] < best[p["baseAsset"]][0]:
                best[p["baseAsset"]] = mine
    return {base: pair for base, (_, pair) in best.items()}


def short(v: Any, digits: int = 6) -> str:
    """Volumes with six digits; the prices stay as they came."""
    return f"{float(v):.{digits}g}"


def line(row: list[Any]) -> str:
    at, o, h, low, c, volume, quote, trades, taker = (row[i] for i in FIELDS)
    return ",".join((str(at // 60_000), *(p.rstrip("0").rstrip(".") if "." in p else p for p in (o, h, low, c)), short(volume), short(quote), str(trades), short(taker)))


def candles(pair: str) -> tuple[str, dict[str, str] | None]:
    try:
        return pair, {name: "\n".join(line(r) for r in ask(f"{BINANCE}/api/v3/klines?symbol={urllib.parse.quote(pair)}&interval={name}&limit={most}")) for name, _, most in CANDLES}
    except Exception as e:  # noqa: BLE001
        print(f"{pair}: {type(e).__name__} {e}")
        return pair, None


def kraken_pairs(listed: dict[str, Any]) -> dict[str, str]:
    """coin -> the pair of Kraken's that a scan would read (Kraken.candle_pairs)."""
    best: dict[str, tuple[int, str]] = {}
    for name, p in ((listed.get("kraken") or {}).get("result") or {}).items():
        base, _, quote = str(p.get("wsname") or "").upper().partition("/")
        base = KRAKEN_NAMES.get(base, base)
        if p.get("status", "online") == "online" and quote in KRAKEN_QUOTES and name.endswith(quote) and base and base not in KRAKEN_QUOTES:
            mine = (KRAKEN_QUOTES.index(quote), name)
            if base not in best or mine[0] < best[base][0]:
                best[base] = mine
    return {base: name for base, (_, name) in best.items()}


def from_kraken(pair: str) -> dict[str, str] | None:
    """Its candles, or None. One request a second is what it allows."""
    try:
        got = {}
        for name, length, most in CANDLES:
            time.sleep(1.1)
            found = ask(f"{KRAKEN}/OHLC?pair={urllib.parse.quote(pair)}&interval={int(length.total_seconds() // 60)}")
            rows = next(v for k, v in found["result"].items() if k != "last")[-most:]
            # Its row in the order of Binance's; it does not say who took the price on offer.
            got[name] = "\n".join(line([t * 1000, o, h, low, c, volume, None, float(average) * float(volume), trades, None, 0]) for t, o, h, low, c, average, volume, trades in rows)
        return got
    except Exception as e:  # noqa: BLE001 - a coin less, not a round less
        print(f"{OF_KRAKEN}{pair}: {type(e).__name__} {e}")
        return None


def on_crypto_com(coin: str) -> tuple[str, dict[str, str] | None]:
    """The coin and its daily closes in dollars, or None."""
    q = {"instrument_name": f"{coin}_USD", "timeframe": "1D", "count": CLOSES}
    try:
        rows = ask(f"{CRYPTO_COM}/get-candlestick?{urllib.parse.urlencode(q)}", 2)["result"]["data"]
        if rows and all(r.get("v") is not None and float(r["v"]) <= 0 for r in rows[-2:]):
            return coin, None  # a closed pair goes on answering, with the price of its last day
        closes = {int(r["t"]): r["c"] for r in rows if float(r["c"]) > 0}
        return coin, {"1d": "\n".join(f"{t // 60_000},{c}" for t, c in sorted(closes.items()))} if closes else None
    except Exception as e:  # noqa: BLE001 - this coin has one confirmation less
        print(f"{OF_CRYPTO_COM}{coin}: {type(e).__name__} {e}")
        return coin, None


def record() -> tuple[dict[str, Any], dict[str, dict[str, str]]]:
    """(the market now, the candles until now). The last candle of each pair has not closed: it goes with the round, as it is now."""
    world = ask(f"{MARKETS}/global")["data"]
    market = coins()
    at = datetime.now(UTC)
    info = [some(s, ("symbol", "baseAsset", "quoteAsset", "status")) for s in ask(f"{BINANCE}/api/v3/exchangeInfo?permissions=SPOT")["symbols"] if s["quoteAsset"] in LISTED]
    pairs = best_pairs(info)
    wanted = sorted({pairs[s] for c in market if (s := str(c["symbol"]).upper()) in pairs})
    with ThreadPoolExecutor(6) as pool:
        read = {pair: got for pair, got in pool.map(candles, wanted) if got}
    if len(read) < len(wanted) * 0.9:
        raise ValueError(f"candles of {len(read)} pairs out of {len(wanted)}")
    if any(pairs.get(s) not in read for s in ("BTC", "ETH")):
        raise ValueError("no candles of Bitcoin or Ether: the next run tries again")
    book = {b["symbol"]: some(b, ("symbol", "bidPrice", "askPrice")) for b in ask(f"{BINANCE}/api/v3/ticker/bookTicker") if b["symbol"] in read}
    listed = lists()
    theirs = kraken_pairs(listed)
    young: list[str] = []
    traded = {str(c["symbol"]).upper() for c in market if (c.get("total_volume") or 0) >= TRADED}
    for s in sorted(traded):
        ours = read.get(pairs.get(s, ""))
        if s in theirs and (ours is None or ours["1d"].count("\n") + 1 < ENOUGH) and (found := from_kraken(theirs[s])):
            read[OF_KRAKEN + theirs[s]] = found
            young.append(theirs[s])
    try:
        for pair, t in (ask(f"{KRAKEN}/Ticker?pair={','.join(young)}")["result"] if young else {}).items():
            book[OF_KRAKEN + pair] = {"symbol": OF_KRAKEN + pair, "bidPrice": t["b"][0], "askPrice": t["a"][0]}
    except Exception as e:  # noqa: BLE001 - without them the spread of these coins is not known
        print(f"The offers of Kraken: {type(e).__name__} {e}")
    there = {str(i.get("base_ccy")).upper() for i in ((listed.get("crypto_com") or {}).get("result") or {}).get("data", []) if i.get("quote_ccy") == "USD"}
    with ThreadPoolExecutor(4) as pool:
        read |= {OF_CRYPTO_COM + coin: got for coin, got in pool.map(on_crypto_com, sorted(traded & there)) if got}
    names = ("total_market_cap", "total_volume")
    small = {k: {"eur": (world.get(k) or {}).get("eur")} for k in names}
    return {
        "format": FORMAT, "at": at.isoformat(timespec="seconds"),
        "global": {"data": {**small, **some(world, ("market_cap_percentage", "market_cap_change_percentage_24h_usd"))}},
        "coins": market, "pairs": info, "book": book, "lists": listed, "news": news(),
        "now": {pair: {name: text.rsplit("\n", 1)[-1] for name, text in got.items()} for pair, got in read.items()},
    }, read  # fmt: skip


def pack(v: Any) -> bytes:
    return gzip.compress(json.dumps(v, ensure_ascii=False, separators=(",", ":")).encode(), 9, mtime=0)


def before(folder: Path, now: datetime) -> dict[str, dict[str, str]]:
    """The candles that are kept already. A pair that did not answer now, or whose coin fell off the list, is still in earlier rounds."""
    try:
        old = json.loads(gzip.decompress((folder / "candles.json.gz").read_bytes()))["pairs"]
        first = (now - KEEP - timedelta(days=1)).timestamp() / 60
        return {pair: got for pair, got in old.items() if int(got["1d"].rsplit("\n", 1)[-1].split(",")[0]) >= first}
    except (OSError, EOFError, KeyError, ValueError, zlib.error):
        return {}


def slot(now: datetime) -> str:
    return (now - (now - datetime(2026, 1, 1, tzinfo=UTC)) % EVERY).strftime("%Y%m%dT%H")


def written(folder: Path) -> dict[str, dict[str, str]]:
    index = folder / "index.json"
    listed = json.loads(index.read_text("utf-8")) if index.is_file() else {}
    return {k: r for k, r in listed.get("rounds", {}).items() if (folder / r["file"]).is_file()} if listed.get("format") == FORMAT else {}


def signed() -> dict[str, str]:
    """For GitHub only: without the run's own pass, it answers few questions an hour to all the machines together."""
    return {"Authorization": f"Bearer {token}"} if (token := os.environ.get("GITHUB_TOKEN")) else {}


def runs() -> list[dict[str, Any]]:
    """The newest runs of the repository, the newest first. Not known: none."""
    repo, me = os.environ.get("GITHUB_REPOSITORY"), os.environ.get("GITHUB_RUN_ID")
    if not repo or not me:
        return []
    try:
        # A pull request from a copy of the repository has runs here too: a stranger must not be able to fill the list.
        found: dict[int, dict[str, Any]] = {}
        for event in ("workflow_dispatch", "schedule"):
            got = ask(f"https://api.github.com/repos/{repo}/actions/runs?event={event}&per_page=100", 3, signed())["workflow_runs"]
            found |= {r["id"]: r for r in got if ((r.get("head_repository") or {}).get("full_name") or repo) == repo}
        return sorted(found.values(), key=lambda r: r["id"], reverse=True)
    except Exception as e:  # noqa: BLE001
        print(f"The other runs: {type(e).__name__} {e}", file=sys.stderr)
        return []


def there(found: list[dict[str, Any]]) -> list[int]:
    """The other runs of these schedules that have not ended."""
    me = int(os.environ.get("GITHUB_RUN_ID") or 0)
    return [r["id"] for r in found if r["id"] != me and r.get("status") != "completed" and r["path"].split("@")[0].endswith(tuple(f"/{f}" for f in OURS))]


def started(found: list[dict[str, Any]], by_itself: bool) -> datetime | None:
    """When the newest run began that somebody outside asked for, or that a run of here did."""
    at = [
        datetime.fromisoformat(r["created_at"]) for r in found
        if r.get("event") == "workflow_dispatch" and ((r.get("triggering_actor") or r.get("actor") or {}).get("type") == "Bot") == by_itself
    ]  # fmt: skip
    return max(at, default=None)


def alone(found: list[dict[str, Any]], now: datetime) -> bool:
    """Nobody outside starts the runs any more. When GitHub does not say, everything stays as it always was."""
    last = started(found, by_itself=False)
    return bool(found) and (last is None or now - last > AWAY)


def wait(now: datetime | None = None) -> int:
    """Seconds until the next slot when it is near, else 0. An earlier run may wait as well, or be about to end: nobody
    leaves it to another, but each next one wakes up a little later and finds the round written. When nobody outside
    starts the runs, one of them stays also when it is far."""
    now = now or datetime.now(UTC)
    left = EVERY - (now - datetime(2026, 1, 1, tzinfo=UTC)) % EVERY
    found = runs()
    earlier = sum(n < int(os.environ.get("GITHUB_RUN_ID") or 0) for n in there(found))
    if left > NEAR and (earlier or not alone(found, now)):
        return 0
    return int((left + SETTLED + min(earlier, 3) * AFTER_ANOTHER).total_seconds())


def tell(path: str, how: str, body: dict[str, Any] | None = None) -> None:
    url = f"https://api.github.com/repos/{os.environ['GITHUB_REPOSITORY']}/actions/workflows/{path}"
    head = {**signed(), "Accept": "application/vnd.github+json", "User-Agent": "GoldSeeker"}
    with urllib.request.urlopen(urllib.request.Request(url, json.dumps(body or {}).encode(), head, method=how), timeout=40):
        pass


def start() -> None:
    """The next run. GitHub also switches a schedule off after two quiet months: it is switched on, in case."""
    for f in OURS:
        try:
            tell(f"{f}/enable", "PUT")
        except OSError as e:
            print(f"{f} was not switched on: {e}")
    for n in range(4):
        try:
            return tell("rounds.yml/dispatches", "POST", {"ref": "main"})
        except OSError as e:
            print(f"The next run was not started: {e}")
            time.sleep(20 * (n + 1))


def follow(now: datetime | None = None, pause: int = 30) -> str:
    """At the end of a run: exactly one starts the next, the last that is there, and only when nobody outside does."""
    if os.environ.get("PRACTICE") == "true":  # started by hand, to see that it can; the one that it starts does not
        start()
        return "practice: started one"
    for _ in range(5):
        at, found = now or datetime.now(UTC), runs()
        if not alone(found, at):
            return "somebody starts them: nothing to do"
        mine = started(found, by_itself=True)
        if mine and at - mine < AGAIN:
            return "one was started a moment ago"
        still = there(found)
        if not still:
            start()
            return "started the next one"
        if max(still) > int(os.environ["GITHUB_RUN_ID"]):
            return "a later run is there, and will do it"
        time.sleep(pause)
    return "an earlier run is there, and will do it"


def merge(mine: Path, folder: Path) -> None:
    """A round that was read but not accepted by GitHub, because another run wrote in between: it is put next to the other's."""
    ours, rounds = written(mine), written(folder)
    new = {k: r for k, r in ours.items() if k not in rounds and k > min(rounds, default="")}
    if not new:
        return
    for r in new.values():
        (folder / r["file"]).write_bytes((mine / r["file"]).read_bytes())
    if max(ours) > max(rounds, default=""):  # else the candles that are there are newer
        (folder / "candles.json.gz").write_bytes((mine / "candles.json.gz").read_bytes())
    save(folder, rounds | new)


def save(folder: Path, rounds: dict[str, dict[str, str]]) -> None:
    (folder / "index.json").write_text(json.dumps({"format": FORMAT, "candles": "candles.json.gz", "rounds": dict(sorted(rounds.items()))}, indent=1), "utf-8")


def main(folder: Path, now: datetime | None = None) -> None:
    now = now or datetime.now(UTC)
    folder.mkdir(parents=True, exist_ok=True)
    rounds = written(folder)
    if slot(now) in rounds:
        print("This round is written already")
        return
    market, read = record()
    file = f"{slot(now)}.json.gz"
    (folder / file).write_bytes(pack(market))
    (folder / "candles.json.gz").write_bytes(pack({"format": FORMAT, "at": market["at"], "pairs": {**before(folder, now), **read}}))
    rounds[slot(now)] = {"file": file, "at": market["at"]}
    rounds = {k: r for k, r in sorted(rounds.items()) if now - datetime.fromisoformat(r["at"]) < KEEP}
    for f in folder.glob("*.json.gz"):
        if f.name != "candles.json.gz" and f.name not in {r["file"] for r in rounds.values()}:
            f.unlink()
    save(folder, rounds)
    print(f"{file}: {len(market['coins'])} coins, {len(read)} pairs, {len(market['lists'])} platforms, {len(market['news'])} feeds")


if __name__ == "__main__":
    if sys.argv[1] == "--wait":
        print(wait())
    elif sys.argv[1] == "--next":
        print(follow())
    elif sys.argv[1] == "--merge":
        merge(Path(sys.argv[2]), Path(sys.argv[3]))
    else:
        main(Path(sys.argv[1]))
