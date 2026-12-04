#!/usr/bin/env bash
set -e
export RGBD_WORKSPACE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)"
source "$RGBD_WORKSPACE/src/rgbd_foundationpose_ros/config/setup_current.env"
if [[ ! -r "${RGBD_ROS_PREFIX:-/opt/ros/$RGBD_ROS_DISTRO}/setup.bash" ||
      ! -r "$RGBD_WORKSPACE/install/local_setup.bash" ]]; then
  echo "Run bash scripts/prepare_rgbd_recorder.sh first." >&2
  exit 2
fi
source "${RGBD_ROS_PREFIX:-/opt/ros/$RGBD_ROS_DISTRO}/setup.bash"
source "$RGBD_WORKSPACE/install/local_setup.bash"
auth_args=()
if [[ "${RGBD_API_REQUIRE_TOKEN:-0}" != 1 && -z "${RGBD_API_TOKEN:-}" ]]; then
  auth_args+=(--no-token)
fi
exec python3 "$RGBD_WORKSPACE/services/recorder_http_current.py" --host 0.0.0.0 --web-dir "$RGBD_WORKSPACE/rgbd_recorder_web_demo" "${auth_args[@]}" "$@"
