#!/usr/bin/env bash
# Initialize only missing machine-wide configuration files.
ensure_hmobot_config() (
  set -e
  local workspace="$1" config_dir="${2:-/etc/hmobot}"
  local kind path digits stage parent
  local -a missing=() elevated=()

  for kind in device upload; do
    if [[ "$kind" == device ]]; then
      path="${RGBD_DEVICE_CONFIG:-$config_dir/device.json}"
    else
      path="${RGBD_UPLOAD_CONFIG:-$config_dir/upload.json}"
    fi
    if [[ "$path" == '~/'* ]]; then
      path="$HOME/${path:2}"
    fi
    if [[ -f "$path" && -r "$path" ]]; then
      continue
    fi
    if [[ -e "$path" || -L "$path" || "$path" != "$config_dir/$kind.json" ]]; then
      printf '无法读取配置 %s，请检查路径和权限。\n' "$path" >&2
      return 2
    fi
    missing+=("$kind")
  done
  (( ${#missing[@]} )) || return 0
  if [[ ! -t 0 ]]; then
    echo "缺少设备或上传配置，请在交互终端运行 bash scripts/prepare_rgbd_recorder.sh。" >&2
    return 2
  fi

  stage="$(mktemp -d)"
  trap 'rm -f -- "$stage/device.json" "$stage/upload.json"; rmdir -- "$stage"' EXIT
  for kind in "${missing[@]}"; do
    if [[ "$kind" == device ]]; then
      while true; do
        read -r -p '请输入机器人 SN 的 6 位数字（例如 000001）: ' digits || return 2
        [[ "$digits" =~ ^[0-9]{6}$ ]] && break
        echo "请输入恰好 6 位数字。" >&2
      done
      /usr/bin/python3 - "$workspace/config/device.example.json" "$stage/device.json" "SN$digits" <<'PY'
import json
import sys
from pathlib import Path

template, destination, sn = sys.argv[1:]
config = json.loads(Path(template).read_text(encoding="utf-8"))
config["sn"] = sn
Path(destination).write_text(json.dumps(config, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
PY
    else
      cp -- "$workspace/config/upload.example.json" "$stage/upload.json"
    fi
  done

  parent="$config_dir"
  while [[ ! -e "$parent" && ! -L "$parent" ]]; do
    parent="$(dirname -- "$parent")"
  done
  if (( EUID != 0 )) && [[ ! -w "$parent" ]]; then
    elevated=(sudo)
  fi
  "${elevated[@]}" bash -s -- "$config_dir" "$stage" "${missing[@]}" <<'INSTALL'
set -e
directory="$1"
stage="$2"
shift 2
[[ -d "$directory" ]] || install -d -m 0755 -- "$directory"
for kind in "$@"; do
  target="$directory/$kind.json"
  if [[ -e "$target" || -L "$target" ]]; then
    continue
  fi
  temporary="$(mktemp -- "$directory/.$kind.XXXXXX")"
  trap 'rm -f -- "$temporary"' EXIT
  install -m 0644 -- "$stage/$kind.json" "$temporary"
  if ln -T -- "$temporary" "$target" 2>/dev/null; then
    printf '已生成 %s\n' "$target"
  else
    [[ -f "$target" && -r "$target" ]]
  fi
  rm -f -- "$temporary"
  trap - EXIT
done
INSTALL
)
