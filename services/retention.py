"""Local retention for sealed, remotely verified RGB-D episodes."""
from datetime import date, datetime, timedelta, timezone
from pathlib import PurePosixPath
import re

from rgbd_foundationpose_ros.utils.activity import capture_active, state_directory, try_lock
from rgbd_foundationpose_ros.utils.episode_archive import MAX_FOLDER_BYTES, archive_root, directory_bytes
from capture_store import episode_directories, episode_summary, read_record, write_record

FRAME_FILES = {"rgb": r"[0-9]+\.png", "depth": r"[0-9]+\.png", "meta": r"[0-9]+(?:\.json|_K\.txt)"}


def frame_folders(episode):
    return [episode / name for name in FRAME_FILES if (episode / name).is_dir()]


def purge_frames(episode, state):
    for folder in frame_folders(episode):
        if folder.is_symlink() or folder.is_mount():
            raise ValueError(f"Unsafe frame folder: {folder}")
        for file in folder.iterdir():
            if capture_active(state):
                return False
            if re.fullmatch(FRAME_FILES[folder.name], file.name) and file.is_file() and not file.is_symlink():
                file.unlink()
        if not any(folder.iterdir()):
            folder.rmdir()
    return True


def verified_time(record):
    try:
        timestamp = datetime.fromisoformat(record["verified_at"])
    except (KeyError, TypeError, ValueError):
        return None
    return timestamp if timestamp.tzinfo is not None else None


def candidates(root, target, remote_root):
    for episode in episode_directories(root):
        summary = episode_summary(episode)
        record = read_record(root, ".upload_state", episode.name) or {}
        if not summary or not summary.get("upload_ready") or record.get("state") != "uploaded":
            continue
        if not re.fullmatch("[a-f0-9]{64}", str(record.get("sha256", ""))):
            continue
        for suffix in (".tar", ".tar.gz"):
            rel = episode.relative_to(root).with_name(episode.name + suffix)
            remote = remote_root / PurePosixPath(rel.as_posix())
            if record.get("destination") == f"{target}:{remote}":
                break
        else:
            continue
        verified = verified_time(record)
        if verified is None:
            continue
        try:
            day = datetime.strptime(episode.name[4:12], "%Y%m%d").date()
        except ValueError:
            continue
        yield day, episode, rel, remote, record["sha256"], verified


def clean_local(root, target, remote_root, verify, dry_run, run, *, limit=MAX_FOLDER_BYTES, now=None):
    state = state_directory(root)
    state.mkdir(parents=True, exist_ok=True)
    now = now or datetime.now(timezone.utc)
    checked = set()
    selected = 0
    with (state / ".upload.lock").open("a") as upload, (state / ".pack.lock").open("a") as pack:
        if not try_lock(upload) or not try_lock(pack) or capture_active(state):
            print("Retention deferred: recorder, packer or uploader is active.")
            return
        rows = sorted(candidates(root, target, remote_root))
        for kind, parent in (("raw", archive_root(root)), ("data", root)):
            total = directory_bytes(parent, run)
            batch_end = date.min
            for day, episode, rel, remote, digest, verified in rows:
                if capture_active(state):
                    return
                archive = archive_root(root) / rel
                if archive.resolve() != archive or episode.resolve() != episode:
                    continue
                payload = [archive] if kind == "raw" and archive.is_file() else []
                if kind == "data":
                    payload = frame_folders(episode)
                if not payload or any(p.is_symlink() or p.is_mount() for p in payload):
                    continue
                markers = read_record(root, ".retention", episode.name) or {}
                expired = now - verified >= timedelta(days=14)
                if not expired and day > batch_end and not markers.get(kind):
                    if total < limit:
                        continue
                    batch_end = day + timedelta(days=6)
                selected += 1
                size = sum(directory_bytes(p, run) for p in payload)
                print(f"{'Would reclaim' if dry_run else 'Checking'} {kind}/{rel.parent}/{episode.name} ({size} bytes)")
                if dry_run:
                    total -= size
                    continue
                if remote not in checked:
                    if not verify(remote, digest):
                        print(f"Skipped: remote checksum mismatch for {remote}")
                        continue
                    if archive.is_file() and run(["sha256sum", "--", str(archive)], timeout=600).split()[0] not in (
                            digest, digest.encode()):
                        print(f"Skipped: local archive checksum mismatch for {archive}")
                        continue
                    checked.add(remote)
                if capture_active(state):
                    return
                # Persist intent before deleting, so an interruption is resumable and cannot trigger repacking.
                markers[kind] = True
                write_record(root, ".retention", episode.name, markers)
                if kind == "raw":
                    archive.unlink()
                elif not purge_frames(episode, state):
                    return
                remaining = sum(directory_bytes(p, run) for p in payload if p.exists())
                total -= size - remaining
                print(f"Reclaimed {size - remaining} bytes from {kind} for {episode.name}")
    if not selected:
        print("No local data or archives due for retention.")
