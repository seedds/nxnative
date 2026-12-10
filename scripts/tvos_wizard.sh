#!/usr/bin/env bash
# Asks for the options of an Apple TV build one by one, shows the command, then runs it:
#   python3 scripts/build_ipa_from_nsp.py <game folder> --platform tvos ...   (docs/tvos.md)
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
SCRIPT="$ROOT/scripts/build_ipa_from_nsp.py"

ask() {
  local prompt="$1" default="${2:-}" reply
  if [[ -n "$default" ]]; then read -r -p "$prompt [$default]: " reply; printf '%s' "${reply:-$default}"
  else read -r -p "$prompt: " reply; printf '%s' "$reply"; fi
}

ask_yn() {
  local prompt="$1" default="${2:-n}" hint reply
  [[ "$default" == "y" ]] && hint="Y/n" || hint="y/N"
  read -r -p "$prompt [$hint]: " reply
  reply="${reply:-$default}"
  [[ "$reply" =~ ^[Yy]$ ]]
}

expand_path() { local p="$1"; printf '%s' "${p/#\~/$HOME}"; }

echo "=== Apple TV build ==="
echo "Press Enter to accept a default or leave an optional field empty."
echo

FOLDER=""
while [[ -z "$FOLDER" ]]; do FOLDER=$(expand_path "$(ask "Game folder (.nsp / .xci / dump / NUP)" "")"); done
CMD=(python3 "$SCRIPT" "$FOLDER" --platform tvos)

if ask_yn "Skip prepare (--skip-prepare: reuse the game an earlier build prepared)?" "n"; then
  CMD+=(--skip-prepare)
else
  KEYS=$(expand_path "$(ask "prod.keys (-k; not needed for a dump, a NUP or a game already extracted)" "")")
  [[ -n "$KEYS" ]] && CMD+=(-k "$KEYS")
fi

MODE=$(ask "Console mode (--mode: docked or handheld)" "docked")
[[ "$MODE" == "handheld" ]] && CMD+=(--mode handheld)

ROMFS=$(ask "Game files (--romfs: bundle = in the app, separate = sent into Library/Caches)" "bundle")
[[ "$ROMFS" == "separate" ]] && CMD+=(--romfs separate)

if ask_yn "Install on the Apple TV (--install)?" "y"; then
  UDID=$(ask "Apple TV UDID (empty: the only paired one)" "")
  if [[ -n "$UDID" ]]; then CMD+=("--install=$UDID"); else CMD+=(--install); fi
  ask_yn "Uninstall the app first (--clean)? This DELETES its saves" "n" && CMD+=(--clean)
  ask_yn "Start the game after installing (--launch)?" "y" && CMD+=(--launch)
elif ask_yn "Build unsigned (--unsigned)?" "n"; then
  CMD+=(--unsigned)
fi

TEAM=$(ask "Signing team ID (--team-id; empty: your Apple Development certificate's)" "")
[[ -n "$TEAM" ]] && CMD+=(--team-id "$TEAM")
BUNDLE_ID=$(ask "Bundle ID (--bundle-id; empty: org.nxnative.<title ID>)" "")
[[ -n "$BUNDLE_ID" ]] && CMD+=(--bundle-id "$BUNDLE_ID")
TITLE_ID=$(ask "Title ID (--title-id; only when the folder holds several games)" "")
[[ -n "$TITLE_ID" ]] && CMD+=(--title-id "$TITLE_ID")

ask_yn "Frame-rate counter (--show-fps)?" "n" && CMD+=(--show-fps)
ask_yn "Swap A and B (--invert-ab)?" "n" && CMD+=(--invert-ab)
ask_yn "Swap X and Y (--invert-xy)?" "n" && CMD+=(--invert-xy)

ICON=$(expand_path "$(ask "Icon image (--icon; empty: the game's)" "")")
[[ -n "$ICON" ]] && CMD+=(--icon "$ICON")
ICONBG=$(ask "Icon back layer, an image or #RRGGBB (--iconbg)" "")
[[ -n "$ICONBG" && ! "$ICONBG" =~ ^#?[0-9A-Fa-f]{3}([0-9A-Fa-f]{3})?$ ]] && ICONBG=$(expand_path "$ICONBG")
[[ -n "$ICONBG" ]] && CMD+=(--iconbg "$ICONBG")
SHELF=$(expand_path "$(ask "Top Shelf image (--shelf; empty: made from the icon)" "")")
[[ -n "$SHELF" ]] && CMD+=(--shelf "$SHELF")

echo "Launch switches, --env KEY=VALUE (one per line, an empty line ends):"
while true; do read -r -p "  env: " PAIR; [[ -z "$PAIR" ]] && break; CMD+=(--env "$PAIR"); done

echo "Files for the game's save, --save-files (folders, files, Minecraft packs; one per line, an empty line ends):"
SAVE_FILES=()
while true; do read -r -p "  path: " P; [[ -z "$P" ]] && break; SAVE_FILES+=("$(expand_path "$P")"); done
[[ ${#SAVE_FILES[@]} -gt 0 ]] && CMD+=(--save-files "${SAVE_FILES[@]}")

echo
echo "=== Command ==="
printf '  '; printf '%q ' "${CMD[@]}"; echo; echo
if ask_yn "Run it?" "y"; then exec "${CMD[@]}"; else echo "Not run."; fi
