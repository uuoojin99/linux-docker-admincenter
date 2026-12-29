#!/bin/sh
# 시험 파일마다 프로세스를 하나씩 띄워 동시에 실행한다 (시험끼리 임시 폴더를 따로 쓴다). 하나라도 실패하면 1.
# 한 번에 하나씩: python3 -m unittest discover -s tests
cd "$(dirname "$0")/.." || exit 1
out=$(mktemp -d); trap 'rm -rf "$out"' EXIT
ls tests/test_*.py | xargs -P "$(nproc)" -I{} sh -c \
    'n=$(basename "$1"); python3 -W ignore -m unittest discover -s tests -p "$n" >"$2/$n" 2>&1 || touch "$2/failed"' _ {} "$out"
for f in "$out"/test_*.py; do
    printf '%s: ' "$(basename "$f")"; grep -E '^Ran|^OK|^FAILED' "$f" | tr '\n' ' '; echo
    if ! tail -n 1 "$f" | grep -q '^OK'; then cat "$f"; fi
done
[ ! -e "$out/failed" ]
