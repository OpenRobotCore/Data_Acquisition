#!/usr/bin/env bash
set -e
export RGBD_WORKSPACE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)"
if [[ "${1:-}" == --prepare-only ]]; then
  exec bash "$RGBD_WORKSPACE/scripts/prepare_rgbd_recorder.sh"
fi
# Web, rqt and ROS launch introspection bypass the terminal recording controls.
api_mode=false
launch_info=false
start_rqt=false
scene_code=""
if [[ "${1:-}" == --api-mode ]]; then
  shift
  api_mode=true
fi
for arg in "$@"; do
  case "$arg" in
    scene_code:=*) scene_code="${arg#scene_code:=}" ;;
    start_rqt:=*) start_rqt="${arg#start_rqt:=}" ;;
    --show-args|-s|--help|-h|--print|-p|--print-description|-d) launch_info=true ;;
  esac
done
if [[ "$launch_info" == false ]]; then
  source "$RGBD_WORKSPACE/scripts/init_hmobot_config.sh"
  ensure_hmobot_config "$RGBD_WORKSPACE"
fi
if [[ "$api_mode" == false && "$launch_info" == false && -z "$scene_code" ]]; then
  if [[ ! -t 0 ]]; then
    echo "Specify scene_code:=000, 001, 002, or 003, or use --api-mode." >&2
    exit 2
  fi
  printf '%s\n' '000 测试' '001 取线' '002 摆线' '003 插接'
  while read -r -p '请选择场景（0–3）: ' scene_code; do
    case "$scene_code" in
      0|000) scene_code=000; break ;;
      1|001) scene_code=001; break ;;
      2|002) scene_code=002; break ;;
      3|003) scene_code=003; break ;;
      *) echo "请输入 0、1、2 或 3。" >&2 ;;
    esac
  done
  [[ -n "$scene_code" ]] || exit 0
  set -- "$@" "scene_code:=$scene_code"
fi
source "$RGBD_WORKSPACE/src/rgbd_foundationpose_ros/config/setup_current.env"
if [[ ! -r "${RGBD_ROS_PREFIX:-/opt/ros/$RGBD_ROS_DISTRO}/setup.bash" ||
      ! -r "$RGBD_WORKSPACE/install/local_setup.bash" ]]; then
  echo "Run bash scripts/prepare_rgbd_recorder.sh first." >&2
  exit 2
fi
source "${RGBD_ROS_PREFIX:-/opt/ros/$RGBD_ROS_DISTRO}/setup.bash"
source "$RGBD_WORKSPACE/install/local_setup.bash"
launch=(ros2 launch rgbd_foundationpose_ros rgbd_recorder_current.launch.py "$@")
if [[ -t 0 && -t 1 && "$api_mode" == false && "$launch_info" == false &&
      "${start_rqt,,}" != true && "$start_rqt" != 1 ]]; then
  exec python3 "$RGBD_WORKSPACE/services/recorder_cli.py" "$scene_code" "${launch[@]}"
fi
exec "${launch[@]}"
