"""Read sealed episodes and keep mutable records beside, outside, the data."""
import json
import os
from pathlib import Path
import tempfile

from rgbd_foundationpose_ros.utils.paths_current import EPISODE_ID, SCENE_NAMES
from rgbd_foundationpose_ros.utils.activity import state_directory


def is_directory(path):
    return path.is_dir() and not path.is_symlink()


def episode_directory(root, episode_id):
    match = EPISODE_ID.fullmatch(episode_id)
    if not match:
        raise FileNotFoundError(episode_id)
    if match["sn"]:
        scene = root / match["scene"]
        date = scene / match["date"]
        if all(is_directory(path) for path in (scene, date, date / episode_id)):
            return date / episode_id
    elif is_directory(root / episode_id):
        return root / episode_id
    raise FileNotFoundError(episode_id)


def episode_directories(root):
    for code in SCENE_NAMES:
        scene = root / code
        if not is_directory(scene):
            continue
        for date in scene.iterdir():
            if not is_directory(date):
                continue
            for directory in date.iterdir():
                match = EPISODE_ID.fullmatch(directory.name)
                if match and match["sn"] and match["scene"] == code and match["date"] == date.name and is_directory(directory):
                    yield directory
    if is_directory(root):
        for directory in root.iterdir():
            match = EPISODE_ID.fullmatch(directory.name)
            if match and not match["sn"] and is_directory(directory):
                yield directory


def episode_summary(directory):
    summary_path = directory / "session_summary.json"
    if not summary_path.is_file() or summary_path.is_symlink():
        return None
    summary = json.loads(summary_path.read_text(encoding="utf-8"))
    if summary.get("sealed") is not True or summary.get("episode_id") != directory.name:
        return None
    return summary


def read_record(root, kind, episode_id):
    for parent in (state_directory(root), root):
        path = parent / kind / (episode_id + ".json")
        if path.is_file() and not path.is_symlink():
            return json.loads(path.read_text(encoding="utf-8"))
    return None


def write_record(root, kind, episode_id, record):
    directory = state_directory(root) / kind
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / (episode_id + ".json")
    fd, temporary = tempfile.mkstemp(dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(record, f, ensure_ascii=False)
            f.write("\n")
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)
