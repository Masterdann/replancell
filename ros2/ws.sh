# Sourced by build.sh and run.sh. ROS 2 setup scripts break on paths with
# spaces: if this workspace lives in one, work through a space-free symlink.
WS_REAL="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
if [[ "$WS_REAL" == *" "* ]]; then
  WS="${TMPDIR:-/tmp}"; WS="${WS%/}/replancell-ros2-$(printf '%s' "$WS_REAL" | cksum | cut -d' ' -f1)"
  [[ -L "$WS" ]] || ln -s "$WS_REAL" "$WS"
else
  WS="$WS_REAL"
fi
cd "$WS"
