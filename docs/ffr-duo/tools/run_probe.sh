#!/bin/bash
# Run shots.sh at 1.43 with DM_PROBE on (log registers when code reaches the given main offsets).
# usage: run_probe.sh <tag> <patched dir> <probe list, e.g. main:0x5250f0,main:0x293218c> [shot frames] [timeout s]
export DM_PROBE="$3" DM_PROBE_LIMIT=40
"$(dirname "$0")/shots.sh" "$1" 1.43 1920x1344 "$2" "${4:-1400}" "${5:-150}"
grep -n -E 'PROBE|probe|WindowInitialize|picture shape|RED' "${FFR_OUT:-$PWD/ffr-out}/$1.log" | head -80
