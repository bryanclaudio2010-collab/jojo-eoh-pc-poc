#!/bin/bash
# Plays the game under tools/catch_exit.c (a minimal debugger) with no time limit, for crashes that end the process
# without a fault line. The log (game output plus what ends the process) goes to $1.
# Build the harness first: clang -O2 tools/catch_exit.c -o out/catch_exit.exe
# Usage: BB_GAME_DIR=<game folder> bash tools/catch_play.sh out/crash_catch.log
cd "$(dirname "$0")/.." || exit 1
export PATH=/c/msys64/clang64/bin:$PATH
game="${BB_GAME_DIR:?Set BB_GAME_DIR to the game folder}"
[ -f out/eboot/boot-linked.bin ] || { echo "out/eboot/boot-linked.bin missing: start the game once with run.py"; exit 1; }
probe="$(cygpath -w "$PWD/out/bb-probe.exe")"
trophies=()
[ -f out/eboot/trophy/trophies.txt ] && trophies=(--trophies out/eboot/trophy)
out/catch_exit.exe -q "$probe" out/eboot/boot-linked.bin --content-profile out/eboot/content.bin --app0 "$game" \
    --user user --timeout 0 "${trophies[@]}" < /dev/null > "$1" 2>&1
echo "exit $?" >> "$1"
