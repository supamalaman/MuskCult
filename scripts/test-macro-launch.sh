#!/usr/bin/env bash
# Checks the macOS launcher path reader and Linux desktop Exec quoting.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
LAUNCHER="$ROOT/macos/Macro.app/Contents/MacOS/Macro"
INSTALLER="$ROOT/scripts/install-launchers.sh"
PLIST="$ROOT/macos/Macro.app/Contents/Info.plist"

fail() {
  echo "FAIL: $*" >&2
  exit 1
}

# Source only the path helper so the launcher itself does not start.
if ! grep -q '^read_saved_path()' "$LAUNCHER"; then
  fail "launcher is missing read_saved_path()"
fi
# shellcheck disable=SC1090
source <(sed -n '/^read_saved_path()/,/^}/p' "$LAUNCHER")

tmp="$(mktemp)"
trap 'rm -f "$tmp"' EXIT
printf '%s\n' '/Users/Ada Lovelace/Apps/MuskCult' >"$tmp"
got="$(read_saved_path "$tmp")"
[[ "$got" == "/Users/Ada Lovelace/Apps/MuskCult" ]] || fail "spaces stripped: [$got]"

printf '%s' $'/tmp/My Apps/MuskCult\r\n' >"$tmp"
got="$(read_saved_path "$tmp")"
[[ "$got" == "/tmp/My Apps/MuskCult" ]] || fail "CRLF not trimmed: [$got]"

if grep -q "tr -d '\[:space:\]'" "$LAUNCHER"; then
  fail "launcher still deletes every whitespace character"
fi

if ! grep -q 'MACRO_LAUNCH_NO_BROWSER=1' "$LAUNCHER"; then
  fail "Macro.app should start the hub with MACRO_LAUNCH_NO_BROWSER=1"
fi
open_count="$(grep -c 'open "http://127.0.0.1:8765/"' "$LAUNCHER" || true)"
[[ "$open_count" == "1" ]] || fail "expected one browser open in the launcher, found $open_count"

if ! grep -q '^desktop_exec_arg()' "$INSTALLER"; then
  fail "installer is missing desktop_exec_arg()"
fi
# shellcheck disable=SC1090
source <(sed -n '/^desktop_exec_arg()/,/^}/p' "$INSTALLER")

quoted="$(desktop_exec_arg "/home/Ada Lovelace/MuskCult/macro-launch/app.py")"
[[ "$quoted" == '"/home/Ada Lovelace/MuskCult/macro-launch/app.py"' ]] || fail "unquoted path: $quoted"

quoted="$(desktop_exec_arg '/tmp/price$"/app')"
[[ "$quoted" == '"/tmp/price\$\"/app"' ]] || fail "reserved characters not escaped: $quoted"

work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
HOME="$work/home" XDG_DATA_HOME="$work/home/.local/share" bash "$INSTALLER" >/dev/null
desktop="$work/home/.local/share/applications/macro-launch.desktop"
grep -q 'Exec=python3 "'"$ROOT"'/macro-launch/app.py"' "$desktop" || fail "macro Exec is not quoted: $(grep '^Exec=' "$desktop")"
musk="$work/home/.local/share/applications/muskcult.desktop"
grep -q 'Exec="'"$ROOT"'/scripts/run-muskcult.sh"' "$musk" || fail "muskcult Exec is not quoted: $(grep '^Exec=' "$musk")"

if grep -q '<string>AppIcon</string>' "$PLIST"; then
  if ! find "$ROOT/macos/Macro.app" -iname 'AppIcon.icns' | grep -q .; then
    fail "Info.plist references AppIcon but the bundle has no icon file"
  fi
fi

echo "macro launch shell checks ok"
