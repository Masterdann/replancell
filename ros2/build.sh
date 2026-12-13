#!/usr/bin/env bash
# Build the ROS 2 workspace inside the pixi environment.
set -e
source "$(dirname "$0")/ws.sh"
pixi run colcon build --symlink-install --base-paths "$WS/src" \
  --build-base "$WS/build" --install-base "$WS/install" \
  --cmake-args -G Ninja -DCMAKE_BUILD_TYPE=Release -DBUILD_TESTING=OFF "$@"
