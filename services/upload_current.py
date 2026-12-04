"""Publish sealed RGB-D episodes to a configured server over rsync/SSH."""
import argparse
from datetime import datetime, timezone
from contextlib import suppress
from functools import partial
import json
import os
from pathlib import Path, PurePosixPath
import re
import shlex
import signal

import subprocess
import time

from rgbd_foundationpose_ros.utils.activity import capture_active, capture_idle_for, state_directory, try_lock
from rgbd_foundationpose_ros.utils.episode_archive import archive_path, ensure_archive, retired
from rgbd_foundationpose_ros.utils.paths_current import default_output_dir
from capture_store import episode_directories, episode_directory, episode_summary, read_record, write_record
from retention import clean_local, verified_time

HOST = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]*@[A-Za-z0-9][A-Za-z0-9.-]*")
DESTINATION = re.compile(r"(?:/[A-Za-z0-9_.-]+)+")


class UploadPaused(Exception):
    pass


def config_values(path):
    data = json.loads(path.read_text(encoding="utf-8"))
    host, dest = (data[key] for key in ("ssh_target", "remote_dir"))
    if not HOST.fullmatch(host):
        raise ValueError("ssh_target must look like user@server")
    if not DESTINATION.fullmatch(dest) or any(part in (".", "..") for part in PurePosixPath(dest).parts):
        raise ValueError("remote_dir must be a dedicated absolute path without spaces")
    ssh_command = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10"]
    if identity := data.get("ssh_identity_file"):
        ssh_command.extend(["-o", "IdentitiesOnly=yes", "-i", str(Path(identity).expanduser())])
    if known_hosts := data.get("ssh_known_hosts_file"):
        ssh_command.extend(["-o", "StrictHostKeyChecking=yes", "-o",
                            "UserKnownHostsFile=" + str(Path(known_hosts).expanduser())])
    bandwidth = data.get("bwlimit_kib", 1024)
    grace = data.get("idle_grace_sec", 30)
    if type(bandwidth) is not int or bandwidth <= 0:
        raise ValueError("bwlimit_kib must be a positive integer")
    if type(grace) is not int or grace < 0:
        raise ValueError("idle_grace_sec must be a non-negative integer")
    return host, PurePosixPath(dest), ssh_command, bandwidth, grace


def run_transfer(command, timeout, *, state):
    if capture_active(state):
        raise UploadPaused()
    process = subprocess.Popen(command, text=True, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, start_new_session=True)
    deadline = time.monotonic() + timeout
    try:
        while True:
            if capture_active(state):
                raise UploadPaused()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise subprocess.TimeoutExpired(command, timeout)
            try:
                stdout, stderr = process.communicate(timeout=min(0.15, remaining))
            except subprocess.TimeoutExpired:
                continue
            if process.returncode:
                raise subprocess.CalledProcessError(process.returncode, command, stdout, stderr)
            return stdout.strip()
    finally:
        if process.returncode is None:
            with suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGTERM)
            try:
                process.communicate(timeout=0.8)
            except subprocess.TimeoutExpired:
                with suppress(ProcessLookupError):
                    os.killpg(process.pid, signal.SIGKILL)
                process.communicate()


def transfer(target, remote_root, archive, relative, ssh_command, bandwidth, run):
    def ssh(command):
        return run([*ssh_command, "--", target, command], timeout=600)

    incoming = remote_root / ".incoming" / relative
    final = remote_root / relative
    checksum = run(["sha256sum", "--", str(archive)], timeout=600).split()[0]
    final_path = shlex.quote(str(final))
    existing = ssh(f"if test -e {final_path}; then sha256sum -- {final_path}; fi")
    if existing:
        if existing.split()[0] != checksum:
            raise ValueError(f"Remote archive already exists with different contents: {final}")
        return final, checksum

    incoming_path = shlex.quote(str(incoming))
    ssh(f"mkdir -p -- {shlex.quote(str(incoming.parent))} {shlex.quote(str(final.parent))}")
    run(
        ["rsync", "-rt", "--partial", "--checksum", "--timeout=45", f"--bwlimit={bandwidth}",
         "-e", shlex.join(ssh_command), "--", str(archive), f"{target}:{incoming}"],
        timeout=7200,
    )
    if ssh(f"sha256sum -- {incoming_path}").split()[0] != checksum:
        raise ValueError(f"Transferred archive differs from local: {incoming}")
    published = ssh(f"mv -nT -- {incoming_path} {final_path} && sha256sum -- {final_path}")
    if published.split()[0] != checksum:
        raise ValueError(f"Published archive differs from local: {final}")
    return final, checksum


def sealed_at(episode):
    directory, summary = episode
    try:
        return datetime.fromisoformat(summary["stopped_at"]).timestamp()
    except (KeyError, TypeError, ValueError):
        return directory.stat().st_mtime


def archive_relative(root, directory):
    return PurePosixPath(directory.relative_to(root).as_posix()).with_name(archive_path(root, directory).name)


def destination(target, remote_root, root, directory):
    return f"{target}:{remote_root / archive_relative(root, directory)}"


def pending(root, directory, expected):
    record = read_record(root, ".upload_state", directory.name) or {}
    return (record.get("state") != "uploaded" or record.get("destination") != expected
            or not record.get("sha256") or verified_time(record) is None)


def deferred(state, grace):
    if capture_active(state):
        print("Upload deferred: capture is active.")
        return True
    if capture_idle_for(state) < grace:
        print("Upload deferred: waiting for the capture idle period.")
        return True
    return False


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path,
                        default=os.environ.get("RGBD_UPLOAD_CONFIG", "/etc/hmobot/upload.json"))
    parser.add_argument("--data-dir", type=Path, default=default_output_dir())
    selection = parser.add_mutually_exclusive_group()
    selection.add_argument("--episode", help="Upload exactly one episode")
    selection.add_argument("--latest", action="store_true", help="Upload the newest episode ready for upload")
    selection.add_argument("--pending", action="store_true", help="Upload pending episodes in seal order after idle grace")
    selection.add_argument("--prune", action="store_true", help="Only check or apply local retention")
    parser.add_argument("--dry-run", action="store_true", help="List candidates locally without connecting")
    args = parser.parse_args()

    try:
        target, remote_root, ssh_command, bandwidth, grace = config_values(args.config.expanduser())
        root = args.data_dir.resolve()
        state = state_directory(root)
        grace = grace if args.pending else 0
        if not args.dry_run and deferred(state, grace):
            return 0
        if args.prune or (args.pending and not args.dry_run):
            def verify(remote_file, digest):
                output = run_transfer([*ssh_command, "--", target, "sha256sum -- " + shlex.quote(str(remote_file))],
                                      600, state=state)
                return output.split()[0] == digest

            try:
                clean_local(root, target, remote_root, verify, args.dry_run, partial(run_transfer, state=state))
            except UploadPaused:
                print("Retention deferred: capture requested.")
                return 0
            except subprocess.SubprocessError as exc:
                print(f"Retention deferred: {exc}")
                if args.prune:
                    return 1
            if args.prune:
                return 0
        if args.episode:
            episodes = [episode_directory(root, args.episode)]
        else:
            episodes = sorted(episode_directories(root))
        sealed = [(p, episode_summary(p) or {}) for p in episodes]
        eligible = [item for item in sealed if item[1].get("upload_ready") is True]
        eligible = [item for item in eligible if archive_path(root, item[0]).is_file() or not retired(root, item[0])]
        if args.latest and eligible:
            eligible = [max(eligible, key=sealed_at)]
        if args.pending:
            eligible = sorted(eligible, key=sealed_at)
            eligible = [item for item in eligible if not archive_path(root, item[0]).is_file()
                        or pending(root, item[0], destination(target, remote_root, root, item[0]))]
        ready = [directory for directory, _ in eligible]
        if args.episode and not ready:
            parser.error(f"Episode not ready for upload: {args.episode}")
    except (KeyError, OSError, TypeError, ValueError) as exc:
        parser.error(str(exc))

    if args.dry_run:
        for directory in ready:
            print(f"{archive_path(root, directory)} -> {destination(target, remote_root, root, directory)}")
        print(f"{len(ready)} sealed episode(s) eligible")
        return 0
    if not ready:
        print("No sealed episodes ready for upload.")
        return 0

    failures = 0
    state.mkdir(parents=True, exist_ok=True)
    run = partial(run_transfer, state=state)
    for directory in ready:
        if deferred(state, grace):
            break
        # Recover missed/failed packing after restart, even with the server offline.
        # Packaging never holds the upload lock that a new recording waits on.
        try:
            archive = ensure_archive(root, directory)
        except (ValueError, OSError) as exc:
            print(f"Could not package {directory.name}: {exc}")
            failures += 1
            continue
        with (state / ".upload.lock").open("a") as lock:
            if not try_lock(lock):
                if args.pending:
                    print("Upload deferred: another uploader is active.")
                    break
                parser.error("An upload already runs for this data directory.")
            if deferred(state, grace):
                break
            if not archive.is_file() and retired(root, directory):
                continue
            relative = archive_relative(root, directory)
            expected = destination(target, remote_root, root, directory)
            if args.pending and not pending(root, directory, expected):
                continue
            record = {"destination": expected, "updated_at": datetime.now(timezone.utc).isoformat(),
                      "state": "uploading"}
            previous = read_record(root, ".upload_state", directory.name) or {}
            if previous.get("state") == "uploaded" and previous.get("destination") == expected:
                verified = verified_time(previous)
                if verified is None and "verified_at" not in previous:
                    verified = verified_time({"verified_at": previous.get("updated_at")})
                if verified is not None:
                    record["verified_at"] = verified.isoformat()
            write_record(root, ".upload_state", directory.name, record)
            stop_batch = False
            try:
                final, digest = transfer(target, remote_root, archive, relative, ssh_command, bandwidth, run)
                record.update(state="uploaded", sha256=digest, archive_bytes=archive.stat().st_size,
                              verified_at=record.get("verified_at") or datetime.now(timezone.utc).isoformat())
                print(f"Uploaded {directory.name} -> {target}:{final}")
            except UploadPaused:
                record.update(state="paused", reason="capture_active")
                stop_batch = True
                print(f"Paused {directory.name}: capture requested.")
            except (OSError, ValueError, subprocess.SubprocessError) as exc:
                record.update(state="failed", error=getattr(exc, "stderr", None) or str(exc))
                stop_batch = isinstance(exc, subprocess.TimeoutExpired) or getattr(exc, "returncode", 0) in {
                    10, 12, 30, 35, 255,
                }
                failures += 1
                print(f"Failed {directory.name}: {record['error']}")
            record["updated_at"] = datetime.now(timezone.utc).isoformat()
            write_record(root, ".upload_state", directory.name, record)
            if stop_batch:
                break
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
