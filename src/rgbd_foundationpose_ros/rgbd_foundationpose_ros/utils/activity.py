"""Cross-process coordination for capture and upload on the same data root."""

import fcntl
import os
import time


def state_directory(root):
    return root.with_name(f".{root.name}.state")


def try_lock(file):
    try:
        fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    return True


def capture_active(state):
    try:
        lock = (state / ".capture.lock").open("r")
    except FileNotFoundError:
        return False
    with lock:
        return not try_lock(lock)


def capture_idle_for(state):
    try:
        return max(0.0, time.time() - (state / ".capture.lock").stat().st_mtime)
    except FileNotFoundError:
        return float("inf")


class CaptureBusyError(RuntimeError):
    pass


class CaptureGuard:
    def __init__(self, root):
        self.state = state_directory(root)
        self.lock = None

    def acquire(self):
        if self.lock is not None:
            raise CaptureBusyError("A recording already owns this capture directory.")
        self.state.mkdir(parents=True, exist_ok=True)
        intent = (self.state / ".capture.lock").open("a")
        try:
            if not try_lock(intent):
                raise CaptureBusyError("Another recorder is already using this capture directory.")
            # Hold capture intent while the uploader notices it and exits.
            with (self.state / ".upload.lock").open("a") as transfer:
                deadline = time.monotonic() + 2.8
                while not try_lock(transfer):
                    if time.monotonic() >= deadline:
                        raise CaptureBusyError("Upload is still stopping. Try starting the recording again.")
                    time.sleep(0.05)
            self.lock = intent
        except BaseException:
            intent.close()
            raise

    def release(self, finished=True):
        if self.lock is None:
            return
        lock, self.lock = self.lock, None
        with lock:
            if finished:
                os.utime(lock.fileno(), None)
