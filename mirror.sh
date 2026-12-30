#!/usr/bin/env bash
# Copies the public sources (news, futures prices) to the branch `mirror`. The newest copy replaces the one before it.
#
#     bash mirror.sh <repository>        in a folder that has mirror.py
set -eu
url=$1
for try in 1 2 3; do
  rm -rf old-mirror new-mirror
  said=0
  git ls-remote --exit-code --heads "$url" mirror > /dev/null || said=$?
  # A source that does not answer keeps its older copy: without the branch at hand nothing is written, unless there is none.
  case $said in
    0) git clone -q --depth 1 --branch mirror "$url" old-mirror ;;
    2) mkdir old-mirror ;;
    *) exit 1 ;;
  esac
  was=
  if [ "$said" -eq 0 ]; then was=$(git -C old-mirror rev-parse HEAD); fi
  mkdir new-mirror
  cp -r old-mirror/. new-mirror/
  rm -rf new-mirror/.git
  python3 mirror.py new-mirror
  git -C new-mirror init -q -b mirror
  git -C new-mirror config user.name "GoldSeeker"
  git -C new-mirror config user.email "app@goldseeker.invalid"
  git -C new-mirror add -A
  git -C new-mirror commit -q -m "Public sources"
  # Only over what was read above: when another run wrote in between, its fresher pages are read first.
  if git -C new-mirror push -q --force-with-lease="mirror:$was" "$url" mirror; then exit 0; fi
  sleep "${PAUSE:-10}"
done
exit 1
