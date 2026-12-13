#!/usr/bin/env bash
# Run a command inside the pixi environment with the workspace overlay sourced:
#   ./run.sh ros2 launch replancell_ros cell.launch.py strategy:=event
set -e
source "$(dirname "$0")/ws.sh"
exec pixi run bash -c 'source "$0/install/setup.bash" && exec "$@"' "$WS" "$@"
