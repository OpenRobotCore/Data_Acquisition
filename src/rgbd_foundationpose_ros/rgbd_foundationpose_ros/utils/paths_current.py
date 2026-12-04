"""Paths and device settings shared by the recorder, HTTP API and uploader."""

from datetime import datetime
import json
import os
from pathlib import Path
import re
import time
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

SCENE_NAMES = {
    "000": "测试",
    "001": "取线",
    "002": "摆线",
    "003": "插接",
}
SCENE_PATTERN = "|".join(SCENE_NAMES)
SN_PATTERN = r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}"
EPISODE_ID = re.compile(
    rf"(?P<scene>{SCENE_PATTERN})_(?P<date>[0-9]{{8}})_[0-9]{{6}}(?:_(?P<sn>{SN_PATTERN}))?"
)


class DeviceConfigError(ValueError):
    pass


def capture_conditions(value):
    if not isinstance(value, dict):
        raise ValueError("capture_conditions must be a JSON object")
    json.dumps(value, ensure_ascii=False, allow_nan=False)
    return value


def load_device_config():
    path = Path(os.environ.get("RGBD_DEVICE_CONFIG", "/etc/hmobot/device.json")).expanduser()
    try:
        config = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(config, dict):
            raise ValueError("expected a JSON object")
        sn = config.get("sn")
        if not isinstance(sn, str) or not re.fullmatch(SN_PATTERN, sn):
            raise ValueError("Invalid sn: use 1–64 ASCII letters, digits, hyphens or underscores")
        timezone = ZoneInfo(config.get("timezone", "Asia/Shanghai"))
        return sn, timezone, capture_conditions(config.get("capture_conditions", {}))
    except (OSError, ValueError, TypeError, ZoneInfoNotFoundError) as exc:
        raise DeviceConfigError(f"{path}: {exc}") from exc


def new_session_path(parent, scene_code, sn, timezone):
    """Reserve a second-resolution directory and return its capture timestamp."""
    for attempt in range(2):
        now = datetime.now(timezone)
        date = now.strftime("%Y%m%d")
        branch = parent / scene_code / date
        if branch.parent.is_symlink() or branch.is_symlink():
            raise OSError(f"Invalid capture directory: {branch}")
        branch.mkdir(parents=True, exist_ok=True)
        path = branch / f"{scene_code}_{date}_{now:%H%M%S}_{sn}"
        try:
            path.mkdir()
            return path, now
        except FileExistsError:
            if attempt == 1:
                raise
            time.sleep(1 - now.microsecond / 1_000_000)


def default_output_dir():
    explicit = os.environ.get("RGBD_OUTPUT_DIR")
    if explicit:
        return str(Path(os.path.expandvars(explicit)).expanduser().resolve())
    workspace = os.environ.get("RGBD_WORKSPACE")
    if workspace:
        return str(Path(workspace).expanduser().resolve() / "data")
    return str(Path.home() / "rgbd_recordings")
