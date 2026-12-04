#!/usr/bin/env bash
set -e
export RGBD_WORKSPACE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)"
export PYTHONPATH="$RGBD_WORKSPACE/src/rgbd_foundationpose_ros${PYTHONPATH:+:$PYTHONPATH}"
exec python3 "$RGBD_WORKSPACE/services/upload_current.py" "$@"
