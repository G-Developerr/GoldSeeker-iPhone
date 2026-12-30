#!/usr/bin/env bash
# Writes the market of these three hours to the branch `rounds`, once. GitHub starts a schedule late, and often not at all:
# so a run stays for the next three hours too, when they are near, and writes them on time.
#
# Then the same engine as in the app looks at them (look.py), so that the owner hears of a chance with everything closed.
#
#     bash rounds.sh <repository>        in a folder that has rounds.py, mirror.py and look.py
#
# ENGINE: the folder of the engine, PYTHON: what runs it. Without them only the market is written.
set -eu
url=$1
pause=${PAUSE:-60}

# `set -e` does not reach into a function that is asked with `||`: every step here says itself what happens when it fails.
take() {
  rm -rf old || return 1
  local said=0
  git ls-remote --exit-code --heads "$url" rounds > /dev/null || said=$?
  # Only when GitHub says that there is no such branch does it begin empty: else a bad moment would erase what is kept.
  case $said in
    0) git clone -q --depth 1 --branch rounds "$url" old ;;
    2) mkdir old ;;
    *) return 1 ;;
  esac
}

new_branch() {
  git -C copy init -q -b rounds &&
    git -C copy config user.name "GoldSeeker" &&
    git -C copy config user.email "app@goldseeker.invalid" &&
    git -C copy add -A &&
    git -C copy commit -q -m "The market every three hours"
}

put() {
  rm -rf mine || return 1
  for try in 1 2 3; do
    [ "$try" -eq 1 ] || sleep $((pause * try))
    take || continue
    rm -rf copy && mkdir copy && cp -r old/. copy/ && rm -rf copy/.git || return 1
    if [ -d mine ]; then python3 rounds.py --merge mine copy || return 1; fi
    python3 rounds.py copy || continue # a source that does not answer now may answer in a minute
    if [ -d old/.git ] && diff -rq --exclude=.git old copy > /dev/null; then return 0; fi
    was=
    if [ -d old/.git ]; then was=$(git -C old rev-parse HEAD) || return 1; fi
    new_branch || return 1
    # Only over what was read above: another run that wrote in between keeps its hours, and this one reads again.
    if git -C copy push -q --force-with-lease="rounds:$was" "$url" rounds; then return 0; fi
    # What this run read stays: by the next try its three hours may be over.
    rm -rf mine copy/.git && mv copy mine || return 1
  done
  return 1
}

# The answer goes in first and is sent after that: of two runs that meet, the one that wrote it sends it.
look() {
  [ -n "${ENGINE:-}" ] && [ -n "${PYTHON:-}" ] && [ -f look.py ] || return 0
  written=
  for try in 1 2 3; do
    [ "$try" -eq 1 ] || sleep $((pause * try))
    share "" && written=yes && break
  done
  [ -n "$written" ] || return 1
  "$PYTHON" look.py --send copy || return 1
  for try in 1 2 3; do
    [ "$try" -eq 1 ] || sleep $((pause * try))
    share --settle && return 0
  done
  return 1
}

share() {
  take && [ -d old/.git ] || return 1
  rm -rf copy && mkdir copy && cp -r old/. copy/ && rm -rf copy/.git || return 1
  # shellcheck disable=SC2086
  "$PYTHON" look.py $1 copy || return 1
  if diff -rq --exclude=.git old copy > /dev/null; then return 0; fi
  was=$(git -C old rev-parse HEAD) && new_branch || return 1
  git -C copy push -q --force-with-lease="rounds:$was" "$url" rounds
}

ok=0
put || ok=1
look || echo "The answer of these hours was not written: the next run tries again"
wait=$(python3 rounds.py --wait)
if [ "$wait" -gt 0 ]; then
  echo "The next three hours begin soon: waiting $wait seconds"
  sleep "$wait"
  ok=0
  put || ok=1
  look || echo "The answer of these hours was not written: the next run tries again"
fi
exit $ok
