#!/usr/bin/env bash
# Run a command in the module's environment. PDDLStream refuses paths with
# spaces, so when this folder's path has one, work through a symlink in TMPDIR.
set -e
HERE="$(cd "$(dirname "$0")" && pwd)"
WS="$HERE"
if [[ "$HERE" == *" "* ]]; then
  WS="${TMPDIR:-/tmp}"; WS="${WS%/}/replancell-hybrid-$(printf %s "$HERE" | cksum | cut -d' ' -f1)"
  [ -L "$WS" ] || ln -s "$HERE" "$WS"
fi
export PYTHONPATH="$(dirname "$HERE"):$WS/vendor/pddlstream:$WS${PYTHONPATH:+:$PYTHONPATH}"
export REPLANCELL_HYBRID="$WS"
export PYTHONHASHSEED=0          # PDDLStream iterates over sets: fix the order
# PDDLStream writes FastDownward's files to $(pwd)/temp and passes that path
# to a shell unquoted, and getcwd() returns the physical path: run from a
# working directory without spaces.
WORK="${TMPDIR:-/tmp}"; WORK="${WORK%/}/replancell-hybrid-work-$(printf %s "$HERE" | cksum | cut -d' ' -f1)"
mkdir -p "$WORK"
# Arguments that name files relative to the caller's directory become absolute.
args=()
for a in "$@"; do
  if [[ "$a" != /* && -e "$a" ]]; then a="$(cd "$(dirname "$a")" && pwd)/$(basename "$a")"; fi
  args+=("$a")
done
cd "$WORK"
exec pixi run --manifest-path "$WS/pixi.toml" "${args[@]}"
