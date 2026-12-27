#!/bin/bash
# All tests, in the image that really runs on servers. Every file is its own process: the panel and the bot both have a `config` module
# and each file prepares its own environment.  Usage: bash .github/run-tests.sh
set -eu
cd "$(dirname "$0")/.."
docker build -q -t panel-under-test . >/dev/null
docker build -q -t panel-tests - >/dev/null <<'D'
FROM panel-under-test
RUN apt-get update -qq && apt-get install -y -qq curl jq git procps iproute2 rsync >/dev/null \
 && python -m ensurepip >/dev/null && python -m pip install -q --root-user-action=ignore pytest pytest-asyncio httpx "setuptools<81"
D
docker run --rm --network none -v "$PWD:/src:ro" --entrypoint bash panel-tests -c '
  one() { d=$(mktemp -d); cp -r /src "$d/w"; cd "$d/w"
    if out=$(python -m pytest -q -W ignore -p no:cacheprovider "$1" 2>&1); then echo "ok    $1  $(tail -n 1 <<<"$out")"; else echo "FAIL  $1"; echo "$out"; exit 1; fi; }
  export -f one; cd /src
  ls tests/test_*.py integrations/gdrive-bot/tests/test_*.py | xargs -P 4 -I{} bash -c "one {}"'
