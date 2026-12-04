#!/usr/bin/env bash
# Build the workspace and provision persistent services for the recording account.
set -euo pipefail

workspace="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)"
with_upload=false
on_boot=false
for option in "$@"; do
  case "$option" in
    --on-boot) on_boot=true ;;
    --with-upload) with_upload=true ;;
    -h|--help)
      echo "Usage: bash scripts/install_rgbd_services.sh [--on-boot] [--with-upload]"
      echo "Run as the recording account. --on-boot enables startup without login."
      echo "--with-upload also installs the system timer for upload and local retention."
      exit 0 ;;
    *) printf 'Unknown option: %s\n' "$option" >&2; exit 2 ;;
  esac
done

if (( EUID == 0 )); then
  echo "Run this script as the recording account. It invokes sudo for system setup when needed." >&2
  exit 2
fi
systemctl --user show-environment >/dev/null
units=(rgbd-recorder-live.service rgbd-http-api-lan.service)
for unit in "${units[@]}"; do
  if [[ "$(systemctl --user show "$unit" -p Transient --value)" == yes ]]; then
    echo "Save the current recording, then stop the old transient services before installing." >&2
    echo "systemctl --user stop rgbd-http-api-lan.service rgbd-recorder-live.service" >&2
    exit 2
  fi
done

bash "$workspace/scripts/prepare_rgbd_recorder.sh"

config="${XDG_CONFIG_HOME:-$HOME/.config}"
install -d -m 0755 -- "$config/systemd/user"
install -d -m 0700 -- "$config/hmobot"
stage="$(mktemp -d)"
trap 'rm -f -- "$stage/rgbd-workspace.env" "$stage/rgbd-upload.env"; rmdir -- "$stage"' EXIT

# systemd EnvironmentFile uses double-quoted values, including paths with spaces.
if [[ "$workspace" == *$'\n'* || "$workspace" == *$'\r'* ]]; then
  echo "The workspace path cannot contain line breaks." >&2
  exit 2
fi
escaped="${workspace//\\/\\\\}"
escaped="${escaped//\"/\\\"}"
printf 'RGBD_SERVICE_WORKSPACE="%s"\n' "$escaped" > "$stage/rgbd-workspace.env"
install -m 0644 -- "$stage/rgbd-workspace.env" "$config/hmobot/rgbd-workspace.env"
for unit in "${units[@]}"; do
  install -m 0644 -- "$workspace/systemd/$unit" "$config/systemd/user/$unit"
done
if [[ "$on_boot" == true ]]; then
  sudo loginctl enable-linger "$(id -un)"
fi
systemctl --user daemon-reload
systemctl --user enable --now "${units[@]}"

if [[ "$with_upload" == true ]]; then
  install_env=/etc/hmobot/rgbd-upload.env
  if [[ -e "$install_env" ]]; then
    sudo sed '/^[[:space:]]*RGBD_UPLOAD_WORKSPACE=/d' "$install_env" > "$stage/rgbd-upload.env"
  else
    : > "$stage/rgbd-upload.env"
  fi
  printf '\nRGBD_UPLOAD_WORKSPACE="%s"\n' "$escaped" >> "$stage/rgbd-upload.env"
  sudo install -d -m 0755 -- /etc/hmobot
  sudo install -m 0644 -- "$stage/rgbd-upload.env" "$install_env"
  sudo install -m 0644 -- "$workspace/systemd/rgbd-upload@.service" "$workspace/systemd/rgbd-upload@.timer" /etc/systemd/system/
  sudo systemctl daemon-reload
  sudo systemctl enable --now "rgbd-upload@$(id -un).timer"
fi

systemctl --user is-active "${units[@]}"
