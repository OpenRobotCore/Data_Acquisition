"""Package a sealed recording outside the recorder process and publish it atomically."""

import argparse
import fcntl
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

from .activity import capture_active, state_directory


MAX_FOLDER_BYTES = 10 * 1024 ** 3


def archive_root(root):
    return root.with_name("raw" if root.name == "data" else root.name + ".raw")


def directory_bytes(path, run=subprocess.check_output):
    if path.is_symlink():
        raise ValueError(f"Storage root must not be a symlink: {path}")
    if not path.exists():
        return 0
    return int(run(["du", "-sb", "--", str(path)], timeout=120).split()[0])


def check_recording_space(root):
    for path in (root, archive_root(root)):
        if directory_bytes(path) >= MAX_FOLDER_BYTES:
            raise OSError(f"{path.name} 已达 10 GiB，请等待上传和回收后再开始采集。")


def retired(root, episode):
    return (state_directory(root) / ".retention" / (episode.name + ".json")).is_file()


def archive_path(root, episode):
    archive = (archive_root(root) / episode.relative_to(root)).with_suffix(".tar")
    previous = archive.with_suffix(".tar.gz")
    if not archive.is_file() and previous.is_file():
        return previous
    return archive


class IdleWriter:
    """Yield CPU and disk to an active recording between bounded tar chunks."""

    def __init__(self, stream, state):
        self.stream = stream
        self.state = state
        self.next_check = 0.0

    def write(self, chunk):
        if time.monotonic() >= self.next_check:
            while capture_active(self.state):
                time.sleep(0.15)
            self.next_check = time.monotonic() + 0.10
        return self.stream.write(chunk)


def ensure_archive(root, episode):
    final = archive_path(root, episode)
    if final.is_file():
        return final
    state = state_directory(root)
    state.mkdir(parents=True, exist_ok=True)
    with (state / ".pack.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        final = archive_path(root, episode)
        if final.is_file():
            return final
        if retired(root, episode):
            raise ValueError(f"Local recording was reclaimed: {episode.name}")
        final = final.with_name(episode.name + ".tar")
        summary = json.loads((episode / "session_summary.json").read_text(encoding="utf-8"))
        if not (summary.get("episode_id") == episode.name and summary.get("sealed") is True
                and summary.get("upload_ready") is True):
            raise ValueError(f"Cannot archive unfinished recording {episode}")
        final.parent.mkdir(parents=True, exist_ok=True)
        # Keep staging on the destination filesystem even for a separately mounted raw/.
        staging = state if state.stat().st_dev == final.parent.stat().st_dev else final.parent
        partial = staging / ("." + final.name + ".part")
        try:
            with partial.open("wb") as output:
                # Keep nanosecond mtimes and make repeated archives byte-identical.
                command = [
                    "tar", "--sort=name", "--format=posix",
                    "--pax-option=exthdr.name=%d/PaxHeaders/%f,delete=atime,delete=ctime",
                    "-cf", "-", "-C", str(episode.parent), "--", episode.name,
                ]
                with subprocess.Popen(command, stdout=subprocess.PIPE) as tar:
                    with tar.stdout:
                        shutil.copyfileobj(tar.stdout, IdleWriter(output, state), length=256 * 1024)
                    if tar.wait():
                        raise OSError(f"tar failed for {episode.name} (exit {tar.returncode})")
                output.flush()
                os.fsync(output.fileno())
            os.replace(partial, final)
        finally:
            partial.unlink(missing_ok=True)
    return final


def schedule_archive(root, episode):
    state = state_directory(root)
    with (state / "pack.log").open("a") as log:
        subprocess.Popen(
            [sys.executable, "-m", "rgbd_foundationpose_ros.utils.episode_archive", str(root), str(episode)],
            stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True,
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("episode", type=Path)
    args = parser.parse_args()
    os.nice(10)
    ensure_archive(args.root.resolve(), args.episode.resolve())
