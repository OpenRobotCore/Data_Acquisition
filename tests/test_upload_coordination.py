"""Exercise real rsync and recording locks against an isolated local receiver."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import tarfile
import time

import pytest

from rgbd_foundationpose_ros.utils.episode_archive import IdleWriter, archive_path, ensure_archive
from rgbd_foundationpose_ros.utils.activity import CaptureGuard, state_directory

WORKSPACE = Path(__file__).resolve().parents[1]


@pytest.fixture
def uploader(tmp_path, monkeypatch):
    rsync = shutil.which("rsync")
    if rsync is None:
        pytest.skip("rsync is required")
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    remote = tmp_path / "receiver"
    raw = tmp_path / "data"
    config = tmp_path / "upload.json"
    config.write_text(json.dumps({
        "ssh_target": "collector@receiver",
        "remote_dir": str(remote),
        "bwlimit_kib": 96,
        "idle_grace_sec": 0,
    }))
    offline = tmp_path / "offline"
    transfer_log = tmp_path / "transfers"
    scripts = {
        "ssh": """#!/usr/bin/env python3
import os, sys
from pathlib import Path
if Path(os.environ["TEST_OFFLINE"]).exists():
    sys.exit(255)
os.execv("/bin/bash", ["bash", "-c", sys.argv[-1]])
""",
        "rsync": r"""#!/usr/bin/env python3
import os, sys
args = sys.argv[1:]
assert "--bwlimit=96" in args
transport = args.index("-e")
del args[transport:transport+2]
args[-1] = args[-1].split(":", 1)[1]
with open(os.environ["TEST_TRANSFERS"], "a") as log:
    log.write(args[-2] + "\n")
os.execv(os.environ["TEST_RSYNC"], ["rsync", *args])
""",
    }
    for name, script in scripts.items():
        path = fake_bin / name
        path.write_text(script)
        path.chmod(0o755)
    monkeypatch.setenv("PATH", f"{fake_bin}:{os.environ['PATH']}")
    monkeypatch.setenv("TEST_OFFLINE", str(offline))
    monkeypatch.setenv("TEST_TRANSFERS", str(transfer_log))
    monkeypatch.setenv("TEST_RSYNC", rsync)
    monkeypatch.setenv("RGBD_UPLOAD_CONFIG", str(config))
    command = [
        "bash", str(WORKSPACE / "scripts/upload_rgbd_sessions.sh"),
        "--data-dir", str(raw), "--pending",
    ]
    return raw, remote, config, offline, transfer_log, command


def make_episode(root, scene, day, ready=True, size=32):
    name = f"{scene}_{day}_010000_TEST"
    directory = root / scene / day / name
    directory.mkdir(parents=True)
    (directory / "frame.bin").write_bytes(os.urandom(size))
    (directory / "session_summary.json").write_text(json.dumps({
        "episode_id": name, "sealed": True, "upload_ready": ready,
        "stopped_at": f"{day[:4]}-{day[4:6]}-{day[6:]}T01:00:01+08:00",
    }))
    return directory


def upload_state(raw, episode):
    path = state_directory(raw) / ".upload_state" / f"{episode.name}.json"
    return json.loads(path.read_text())["state"]


def test_capture_preempts_upload_and_pending_resumes(uploader):
    raw, remote, config, _, log, command = uploader
    episode = make_episode(raw, "002", "20261203", size=768 * 1024)
    final = remote / (str(episode.relative_to(raw)) + ".tar")
    guard = CaptureGuard(raw)
    worker = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        deadline = time.monotonic() + 8
        while not log.exists() and worker.poll() is None and time.monotonic() < deadline:
            time.sleep(0.025)
        assert log.exists()
        # Wait until rsync has received payload, with the transfer still rate-limited.
        staging = remote / ".incoming" / final.relative_to(remote)
        deadline = time.monotonic() + 4
        while not any(path.stat().st_size > 0 for path in staging.parent.glob("." + staging.name + ".*")):
            assert time.monotonic() < deadline, "rsync did not create an incomplete staged file"
            time.sleep(0.04)
        start = time.monotonic()
        guard.acquire()
        assert time.monotonic() - start < 3
        output, errors = worker.communicate(timeout=5)
        assert worker.returncode == 0, output + errors
        assert upload_state(raw, episode) == "paused"
        assert not final.exists() and staging.is_file()
        blocked = subprocess.run(command, check=True, capture_output=True, text=True, timeout=10)
        assert "capture is active" in blocked.stdout
        assert len(log.read_text().splitlines()) == 1
    finally:
        guard.release()
        if worker.poll() is None:
            worker.terminate()
            worker.wait(timeout=6)

    settings = json.loads(config.read_text())
    config.write_text(json.dumps({**settings, "idle_grace_sec": 30}))
    grace = subprocess.run(command, check=True, capture_output=True, text=True, timeout=10)
    assert "idle period" in grace.stdout
    config.write_text(json.dumps(settings))
    subprocess.run(command, check=True, timeout=30)
    assert upload_state(raw, episode) == "uploaded"
    assert final.read_bytes() == archive_path(raw, episode).read_bytes()
    with tarfile.open(final, "r:") as packed:
        assert packed.extractfile(episode.name + "/frame.bin").read() == (episode / "frame.bin").read_bytes()
    assert not staging.exists()


def test_network_recovery_drains_all_ready_in_seal_order(uploader):
    raw, remote, _, offline, log, command = uploader
    first = make_episode(raw, "003", "20261201")
    second = make_episode(raw, "001", "20261202")
    third = make_episode(raw, "002", "20261203")
    incomplete = make_episode(raw, "000", "20261204", ready=False)
    offline.touch()
    result = subprocess.run(command, capture_output=True, text=True, timeout=10)
    assert result.returncode == 1
    assert upload_state(raw, first) == "failed" and not log.exists()
    offline.unlink()
    subprocess.run(command, check=True, timeout=30)
    assert [Path(line).name for line in log.read_text().splitlines()] == [
        first.name + ".tar", second.name + ".tar", third.name + ".tar",
    ]
    assert not (remote / (str(incomplete.relative_to(raw)) + ".tar")).exists()
    subprocess.run(command, check=True, timeout=10)
    assert len(log.read_text().splitlines()) == 3


def test_failed_pack_keeps_source_and_retry_publishes_one_archive(tmp_path, monkeypatch):
    data = tmp_path / "data"
    episode = make_episode(data, "003", "20261203")
    final = archive_path(data, episode)
    with monkeypatch.context() as patch:
        def fail(*args, **kwargs):
            raise OSError("disk full")
        patch.setattr(IdleWriter, "write", fail)
        with pytest.raises(OSError, match="disk full"):
            ensure_archive(data, episode)
    assert episode.is_dir() and not final.exists()
    assert not list(tmp_path.rglob("*.part"))
    assert ensure_archive(data, episode) == final
    contents = final.read_bytes()
    final.unlink()
    assert ensure_archive(data, episode).read_bytes() == contents


def test_async_pack_waits_for_capture_without_blocking_start(tmp_path):
    from rgbd_foundationpose_ros.utils.episode_archive import schedule_archive
    data = tmp_path / "data"
    episode = make_episode(data, "003", "20261203", size=2 * 1024 * 1024)
    guard = CaptureGuard(data)
    guard.acquire()
    try:
        schedule_archive(data, episode)
        final = archive_path(data, episode)
        deadline = time.monotonic() + 5
        while not list(state_directory(data).glob("*.part")):
            assert time.monotonic() < deadline
            time.sleep(0.02)
        assert not final.exists()
    finally:
        guard.release()
    deadline = time.monotonic() + 8
    while not final.exists():
        assert time.monotonic() < deadline
        time.sleep(0.02)
    assert not list(tmp_path.rglob("*.part"))
    assert not list(data.rglob("*.tar"))


def test_existing_gzip_episode_keeps_its_upload_destination(uploader):
    data, remote, _, _, log, command = uploader
    episode = make_episode(data, "001", "20261203")
    new_archive = archive_path(data, episode)
    previous = new_archive.with_suffix(".tar.gz")
    previous.parent.mkdir(parents=True)
    with tarfile.open(previous, "w:gz") as packed:
        packed.add(episode, arcname=episode.name)
    subprocess.run(command, check=True, timeout=10)
    received = remote / episode.relative_to(data).parent / previous.name
    assert received.read_bytes() == previous.read_bytes()
    assert not new_archive.exists()
    subprocess.run(command, check=True, timeout=10)
    assert len(log.read_text().splitlines()) == 1


def test_pending_reverifies_uploaded_episode_with_missing_verification_time(uploader):
    data, _, _, _, log, command = uploader
    episode = make_episode(data, "002", "20261203")
    subprocess.run(command, check=True, timeout=10)
    path = state_directory(data) / ".upload_state" / f"{episode.name}.json"
    record = json.loads(path.read_text())
    record["verified_at"] = "invalid"
    path.write_text(json.dumps(record))
    subprocess.run(command, check=True, timeout=10)
    updated = json.loads(path.read_text())
    assert updated["state"] == "uploaded" and updated["sha256"] == record["sha256"]
    assert updated["verified_at"] != "invalid"
    assert len(log.read_text().splitlines()) == 1
