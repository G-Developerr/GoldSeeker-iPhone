"""What the market of these three hours means, found while the owner's computer and phone are closed, and told to the phone.

Runs in the free GitHub Actions of the public page's repository, after rounds.py. The engine is the one of the published
page (engine/goldseeker.zip of the branch gh-pages), so it is always the version that the owner has. It proposes, it
never buys, and it knows nothing of the owner (backend/app/services/lookout.py).

    look.py --engine <folder>      brings the engine, whole or not at all
    look.py <folder>               writes the answer of the newest round, if it is not there
    look.py --send <folder>        sends what waits, and writes sent.json
    look.py --settle <folder>      writes down in the newest copy what was sent

From the environment: GOLDSEEKER_PUSH (the code that the phone showed; may be missing), GITHUB_TOKEN, GITHUB_REPOSITORY,
GITHUB_REPOSITORY_OWNER, GITHUB_RUN_ID.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import logging
import os
import sys
import tempfile
import urllib.parse
import urllib.request
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
ENGINE = "engine/goldseeker.zip"
SENT = Path("sent.json")
BOT = "github-actions[bot]"  # whose pass the runs use


def bring(folder: Path) -> None:
    """Checked against the list of the page, which is written in the same push."""
    base = f"https://raw.githubusercontent.com/{os.environ['GITHUB_REPOSITORY']}/gh-pages"

    def read(path: str) -> bytes:
        with urllib.request.urlopen(f"{base}/{path}", timeout=60) as r:
            return r.read()

    listed = json.loads(read("files.json"))
    body = read(ENGINE)
    if hashlib.sha256(body).hexdigest() != listed["files"][ENGINE]["hash"]:
        sys.exit("The engine is not the one of the list: a new version is being published")
    with zipfile.ZipFile(io.BytesIO(body)) as z:
        z.extractall(folder)
    print(f"The engine of {listed['version']}")


def begin(folder: Path) -> Any:
    """An empty GoldSeeker in the memory of this machine. The key locks nothing that stays: it is thrown away with it."""
    for part in ("src", "lib"):
        sys.path.insert(0, str(folder / part))
    os.environ.setdefault("GOLDSEEKER_ENCRYPTION_KEYS", base64.b64encode(os.urandom(32)).decode())
    os.environ["GOLDSEEKER_DATABASE_URL"] = f"sqlite:///{tempfile.mkdtemp()}/look.db"
    logging.basicConfig(level=logging.INFO, format="%(name)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)  # it would write the address of the phone in a public log
    from app.services import lookout

    return lookout


def answer(lookout: Any, folder: Path, who: str) -> None:
    from app import models  # noqa: F401
    from app.core.db import Base, get_engine, session_factory
    from app.services.venues import seed_venues

    Base.metadata.create_all(get_engine())
    with session_factory()() as db:
        seed_venues(db)
        db.commit()
        lookout.step(folder, db, lookout.phase3(os.environ.get("GITHUB_TOKEN")), lookout.device_of(os.environ.get("GOLDSEEKER_PUSH")), who)


def issue(title: str, text: str, key: str) -> bool:
    """GitHub writes to the owner by itself when somebody names them: a mail, and its own app if they have it."""
    url, sign = f"https://api.github.com/repos/{os.environ['GITHUB_REPOSITORY']}/issues", f"<!-- {key} -->"
    head = {"Authorization": f"Bearer {os.environ['GITHUB_TOKEN']}", "Accept": "application/vnd.github+json", "User-Agent": "GoldSeeker"}
    body = json.dumps({"title": title, "body": f"{text}\n\n@{os.environ['GITHUB_REPOSITORY_OWNER']}\n\n{sign}"}).encode()
    try:
        # A run that was cut off after it had sent it could not write that down.
        # Only what this wrote itself: anybody may open an issue in a public repository, also one with the same sign.
        mine = f"{url}?state=all&per_page=20&creator={urllib.parse.quote(BOT)}"
        with urllib.request.urlopen(urllib.request.Request(mine, headers=head), timeout=30) as r:  # noqa: S310
            lately = [i for i in json.load(r) if (i.get("user") or {}).get("login") == BOT]
        cut = (datetime.now(UTC) - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        if any(sign in (i["body"] or "") and i["created_at"] > cut for i in lately):
            return True
        with urllib.request.urlopen(urllib.request.Request(url, data=body, method="POST", headers=head), timeout=30) as r:  # noqa: S310
            return r.status == 201
    except OSError as e:
        print(f"GitHub did not take the message: {type(e).__name__}", file=sys.stderr)
        return False


def main(args: list[str]) -> None:
    if args[0] == "--engine":
        return bring(Path(args[1]))
    folder, who = Path(args[-1]), os.environ.get("GITHUB_RUN_ID", "here")
    lookout = begin(Path(os.environ.get("ENGINE", HERE / "engine")))
    if args[0] == "--send":
        SENT.write_text(json.dumps(lookout.send(folder, lookout.device_of(os.environ.get("GOLDSEEKER_PUSH")), who, issue)), "utf-8")
    elif args[0] == "--settle":
        lookout.settle(folder, json.loads(SENT.read_text("utf-8")))
    else:
        answer(lookout, folder, who)


if __name__ == "__main__":
    main(sys.argv[1:])
