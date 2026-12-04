#!/usr/bin/env bash
# First-run dependency installation and source-aware build reuse.
set -e -o pipefail

# Ubuntu ROS packages and their Python extensions use the system interpreter.
system_python=/usr/bin/python3
unset PYTHONHOME
export PYTHONNOUSERSITE=1
workspace="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)"
config_dir="$workspace/src/rgbd_foundationpose_ros/config"
source "$config_dir/setup_current.env"
ros_prefix="${RGBD_ROS_PREFIX:-/opt/ros/$RGBD_ROS_DISTRO}"
source /etc/os-release
if [[ "$ID" != ubuntu || "${UBUNTU_CODENAME:-$VERSION_CODENAME}" != "$RGBD_UBUNTU_CODENAME" ]]; then
  echo "Automatic setup supports Ubuntu 22.04 and ROS 2 Humble. Detected: $PRETTY_NAME" >&2
  exit 1
fi
source "$workspace/scripts/init_hmobot_config.sh"
ensure_hmobot_config "$workspace"
export LANG="${LANG:-C.UTF-8}"
missing=()
while IFS= read -r package || [[ -n "$package" ]]; do
  [[ -z "$package" || "$package" == \#* ]] && continue
  package="${package//@ROS_DISTRO@/$RGBD_ROS_DISTRO}"
  if [[ "$(dpkg-query -W -f='${db:Status-Status}' "$package" 2>/dev/null || true)" != installed ]]; then
    missing+=("$package")
  fi
done < "$config_dir/dependencies_current.txt"
if (( ${#missing[@]} )); then
  echo "Installing missing dependencies: ${missing[*]}"
  elevate=()
  if (( EUID != 0 )); then elevate=(sudo); fi
  "${elevate[@]}" apt-get update
  "${elevate[@]}" apt-get install -y curl ca-certificates python3 software-properties-common
  "${elevate[@]}" add-apt-repository -y universe
  if ! apt-cache policy "ros-$RGBD_ROS_DISTRO-ros-base" | grep -Eq 'Candidate: [0-9]'; then
    # Official ROS repository/keyring bootstrap; no downloaded shell is executed.
    version="$(curl -fsSL https://api.github.com/repos/ros-infrastructure/ros-apt-source/releases/latest |
      "$system_python" -c 'import json,sys; print(json.load(sys.stdin)["tag_name"])')"
    download_dir="$(mktemp -d)"
    deb="$download_dir/ros2-apt-source.deb"
    curl -fL "https://github.com/ros-infrastructure/ros-apt-source/releases/download/${version}/ros2-apt-source_${version}.${RGBD_UBUNTU_CODENAME}_all.deb" -o "$deb"
    "${elevate[@]}" dpkg -i "$deb"
    rm -f -- "$deb"
    rmdir -- "$download_dir"
  fi
  "${elevate[@]}" apt-get update
  if [[ ! -f "$ros_prefix/setup.bash" ]]; then
    # Required by ROS Humble's Ubuntu 22.04 installation instructions.
    "${elevate[@]}" apt-get install -y --only-upgrade systemd udev libsystemd0 libudev1
  fi
  "${elevate[@]}" apt-get install -y "${missing[@]}"
fi
source "$ros_prefix/setup.bash"
fingerprint="$("$system_python" - "$workspace" "$ros_prefix" <<'PY'
import hashlib, pathlib, sys
root = pathlib.Path(sys.argv[1]).resolve()
h = hashlib.sha256((str(root) + sys.executable + sys.version + sys.argv[2]).encode())
h.update((root / 'scripts' / 'prepare_rgbd_recorder.sh').read_bytes())
for p in sorted((root / 'src' / 'rgbd_foundationpose_ros').rglob('*')):
    if not p.is_file() or any(x in {'__pycache__', '.pytest_cache'} for x in p.parts):
        continue
    if p.name.endswith(('.pyc', '.bak')):
        continue
    h.update(str(p.relative_to(root)).encode())
    h.update(p.read_bytes())
print(h.hexdigest())
PY
)"
stamp="$workspace/install/.rgbd_setup_current"
if [[ -f "$workspace/install/local_setup.bash" && -f "$stamp" && "$(cat "$stamp")" == "$fingerprint" ]]; then
  source "$workspace/install/local_setup.bash"
  if "$system_python" -c 'from rgbd_foundationpose_ros.srv import EpisodeControl; from rgbd_foundationpose_ros.msg import RecorderStatus; from rgbd_foundationpose_ros.rgbd_recorder_backend_node import RGBDFrameSaverNode; from rgbd_foundationpose_ros.rqt_rgbd_recorder_plugin import RQTRGBDRecorderPlugin'; then
    echo "SETUP_REUSED: dependencies installed; workspace build unchanged."
    exit 0
  fi
fi
echo "Building the RGB-D recorder workspace: $workspace"
cd -- "$workspace"
# Reconfigure this package to discard a Python path cached by a failed build.
"$system_python" "$(command -v colcon)" build --symlink-install --packages-select rgbd_foundationpose_ros \
  --cmake-clean-cache --cmake-args -DBUILD_TESTING=OFF \
  "-DPython3_EXECUTABLE=$system_python" "-DPYTHON_EXECUTABLE=$system_python"
source "$workspace/install/local_setup.bash"
"$system_python" - <<'PY'
from rgbd_foundationpose_ros.msg import RecorderStatus
from rgbd_foundationpose_ros.srv import EpisodeControl
from rgbd_foundationpose_ros.rgbd_recorder_backend_node import RGBDFrameSaverNode
from rgbd_foundationpose_ros.rqt_rgbd_recorder_plugin import RQTRGBDRecorderPlugin
PY
printf '%s\n' "$fingerprint" > "$stamp"
echo "SETUP_READY: installation and build succeeded. Future launches reuse this build."
