"""Run the uploader's local retention against isolated episode trees."""
from datetime import datetime, timedelta, timezone
from functools import partial
from hashlib import sha256
import json
from pathlib import Path, PurePosixPath
import subprocess
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "services"))
from capture_store import read_record, write_record
from retention import clean_local
from rgbd_foundationpose_ros.utils.activity import CaptureGuard
from rgbd_foundationpose_ros.utils import episode_archive as archives

SERVER = PurePosixPath("/receiver/raw")
NOW = datetime(2026, 12, 18, tzinfo=timezone.utc)


def sample(root, day, size, age=1, state="uploaded", suffix=".tar"):
    name = f"002_202612{day:02}_010000_TEST"
    ep = root / "002" / name[4:12] / name
    ep.mkdir(parents=True)
    (ep / "rgb").mkdir()
    (ep / "rgb/000000.png").write_bytes(b"x" * size)
    (ep / "session_summary.json").write_text(json.dumps(dict(episode_id=name, sealed=True, upload_ready=True)))
    arc = archives.archive_path(root, ep).with_suffix(suffix)
    arc.parent.mkdir(parents=True, exist_ok=True)
    arc.write_bytes(b"raw")
    dest = SERVER / ep.relative_to(root).parent / arc.name
    write_record(root, ".upload_state", name, dict(state=state, sha256=sha256(b"raw").hexdigest(),
                 destination=f"u@host:{dest}", verified_at=(NOW - timedelta(days=age)).isoformat()))
    return ep, arc


def cleaner(root, limit, verify=lambda p, h: True):
    return partial(clean_local, root, "u@host", SERVER, verify,
                   run=subprocess.check_output, now=NOW, limit=limit)


def test_expiry_dry_run_recheck_and_repack_protection(tmp_path):
    root = tmp_path / "data"
    ep, arc = sample(root, 1, 20, age=14, suffix=".tar.gz")
    fresh, fresh_arc = sample(root, 2, 20, age=13)
    failed, failed_arc = sample(root, 3, 20, age=16, state="failed")
    clean = cleaner(root, 10**9)
    clean(dry_run=True)
    cleaner(root, 10**9, lambda *a: False)(dry_run=False)
    guard = CaptureGuard(root)
    guard.acquire()
    try:
        clean(dry_run=False)
    finally:
        guard.release()
    assert arc.exists() and (ep / "rgb/000000.png").exists()
    clean(dry_run=False)
    clean(dry_run=False)
    assert not arc.exists() and not (ep / "rgb").exists()
    assert (ep / "session_summary.json").is_file()
    assert read_record(root, ".retention", ep.name) == {"raw": True, "data": True}
    with pytest.raises(ValueError, match="reclaimed"):
        archives.ensure_archive(root, ep)
    assert fresh_arc.exists() and failed_arc.exists() and (failed / "rgb/000000.png").is_file()


def test_independent_quota_batch_and_new_capture_gate(tmp_path, monkeypatch):
    root = tmp_path / "data"
    first, a = sample(root, 1, 50000)
    last, b = sample(root, 7, 2000)
    next_week, c = sample(root, 8, 2000)
    limit = archives.directory_bytes(root) - 1000
    monkeypatch.setattr(archives, "MAX_FOLDER_BYTES", limit)
    with pytest.raises(OSError, match="10 GiB"):
        archives.check_recording_space(root)
    cleaner(root, limit)(dry_run=False)
    assert not (first / "rgb").exists() and not (last / "rgb").exists()
    assert (next_week / "rgb").exists() and all(p.exists() for p in (a,b,c))
    archives.check_recording_space(root)
    a.write_bytes(b"x" * limit)
    record = read_record(root, ".upload_state", first.name)
    record["sha256"] = sha256(a.read_bytes()).hexdigest()
    write_record(root, ".upload_state", first.name, record)
    cleaner(root, limit)(dry_run=False)
    assert not a.exists() and not b.exists() and c.exists()
    assert (next_week / "rgb").exists()


def test_invalid_verification_time_does_not_block_other_episodes(tmp_path):
    root = tmp_path / "data"
    old, old_archive = sample(root, 1, 20, age=16)
    valid, valid_archive = sample(root, 2, 20, age=16)
    record = read_record(root, ".upload_state", old.name)
    del record["verified_at"]
    write_record(root, ".upload_state", old.name, record)
    cleaner(root, 10**9)(dry_run=False)
    assert old_archive.is_file() and (old / "rgb/000000.png").is_file()
    assert not valid_archive.exists() and not (valid / "rgb").exists()
