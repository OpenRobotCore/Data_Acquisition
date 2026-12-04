"""Verify first-run machine config without writing to /etc."""

import errno
import json
import os
from pathlib import Path
import pty
import select
import subprocess
import time


ROOT = Path(__file__).resolve().parents[1]
HELPER = ROOT / "scripts/init_hmobot_config.sh"


def command(directory):
    return [
        "bash", "-c", 'unset RGBD_DEVICE_CONFIG RGBD_UPLOAD_CONFIG; source "$1"; ensure_hmobot_config "$2" "$3"',
        "--", str(HELPER), str(ROOT), str(directory),
    ]


def interactive_setup(directory, answer=b""):
    master, slave = pty.openpty()
    process = subprocess.Popen(command(directory), stdin=slave, stdout=slave, stderr=slave)
    os.close(slave)
    output = bytearray()
    try:
        if answer:
            os.write(master, answer)
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if select.select([master], [], [], 0.1)[0]:
                try:
                    block = os.read(master, 4096)
                except OSError as error:
                    if error.errno != errno.EIO:
                        raise
                    break
                if not block:
                    break
                output.extend(block)
            elif process.poll() is not None:
                break
        text = output.decode("utf-8", errors="replace")
        assert process.wait(timeout=1) == 0, text
        return text
    finally:
        os.close(master)
        if process.poll() is None:
            process.kill()
            process.wait()


def test_first_start_creates_missing_directory_with_zero_padded_sn(tmp_path):
    directory = tmp_path / "etc" / "hmobot"
    text = interactive_setup(directory, b"123\n000001\n")
    assert "请输入恰好 6 位数字" in text
    device = json.loads((directory / "device.json").read_bytes())
    template = json.loads((ROOT / "config/device.example.json").read_bytes())
    assert device == {**template, "sn": "SN000001"}
    assert (directory / "upload.json").read_bytes() == (ROOT / "config/upload.example.json").read_bytes()
    assert sorted(path.name for path in directory.iterdir()) == ["device.json", "upload.json"]


def test_missing_upload_config_preserves_existing_device(tmp_path):
    directory = tmp_path / "hmobot"
    directory.mkdir()
    original = b'{"sn":"SN001","capture_conditions":{"lighting":"backlit"}}\n'
    (directory / "device.json").write_bytes(original)
    assert "请输入机器人 SN" not in interactive_setup(directory)
    assert (directory / "device.json").read_bytes() == original
    assert (directory / "upload.json").is_file()
    result = subprocess.run(command(directory), stdin=subprocess.DEVNULL, capture_output=True, timeout=5)
    assert result.returncode == 0 and not result.stdout


def test_missing_config_exits_cleanly_in_noninteractive_start(tmp_path):
    directory = tmp_path / "hmobot"
    result = subprocess.run(command(directory), stdin=subprocess.DEVNULL, capture_output=True, timeout=5, text=True)
    assert result.returncode == 2 and "prepare_rgbd_recorder.sh" in result.stderr
    assert not directory.exists()
