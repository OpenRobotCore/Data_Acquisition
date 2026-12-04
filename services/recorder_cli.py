"""Run one interactive recording using the existing ROS episode service."""

from contextlib import suppress
from datetime import timedelta
import fcntl
import os
from pathlib import Path
import select
import signal
import subprocess
import sys
import tempfile
import termios
import time
import tty
import uuid

import rclpy
from rclpy.signals import SignalHandlerOptions

from rgbd_foundationpose_ros.msg import RecorderStatus
from rgbd_foundationpose_ros.srv import EpisodeControl
from rgbd_foundationpose_ros.utils.paths_current import SCENE_NAMES


def confirm_start(scene):
    while True:
        answer = input(f"场景 {scene} {SCENE_NAMES[scene]}。开始采集？[Y/n] ").strip().lower()
        if answer in ("", "y", "yes"):
            return True
        if answer in ("n", "no"):
            return False
        print("请输入 Y 或 N，或直接按回车。")


def call_recorder(node, client, operation, **fields):
    request = EpisodeControl.Request(operation=operation, **fields)
    for _ in range(2):
        future = client.call_async(request)
        rclpy.spin_until_future_complete(node, future, timeout_sec=5)
        if not future.done():
            future.cancel()
            continue
        result = future.result()
        if not result.success:
            raise RuntimeError(result.message or result.error_code)
        return result
    raise RuntimeError(f"采集服务响应超时（{operation}）")


def monitor_recording(node, process, current_status, interrupted):
    fd = sys.stdin.fileno()
    settings = termios.tcgetattr(fd)
    started = time.monotonic()
    answer = ""
    last_line = ""
    print("采集中。回车停止并保存，输入 N 后回车继续。", flush=True)
    try:
        tty.setcbreak(fd, termios.TCSANOW)
        while not interrupted():
            rclpy.spin_once(node, timeout_sec=0.15)
            if process.poll() is not None:
                raise RuntimeError("采集后端提前退出")
            status = current_status()
            saved = status.recorded_frames if status else 0
            elapsed = str(timedelta(seconds=int(time.monotonic() - started)))
            waiting = " · 等待同步帧" if not status or not 0 <= status.last_frame_age_sec <= 2 else ""
            line = f"已保存 {saved} 组 RGB-D · {elapsed}{waiting} · 停止并保存？[Y/n] {answer}"
            if line != last_line:
                print(f"\r\x1b[2K{line}", end="", flush=True)
                last_line = line
            if not select.select([fd], [], [], 0)[0]:
                continue
            keys = os.read(fd, 64)
            if not keys:
                return
            for key in keys:
                if key == 4:
                    return
                if key in (10, 13):
                    choice = answer.strip().lower()
                    if choice in ("", "y", "yes"):
                        return
                    if choice not in ("n", "no"):
                        print("\r\x1b[2K请输入 Y 或 N，或直接按回车。", flush=True)
                        last_line = ""
                    answer = ""
                elif key in (8, 127):
                    answer = answer[:-1]
                elif 32 <= key < 127 and len(answer) < 12:
                    answer += chr(key)
    finally:
        with suppress(termios.error):
            termios.tcsetattr(fd, termios.TCSANOW, settings)
        print("\r\x1b[2K", end="", flush=True)


def stop_launch(process):
    if process.poll() is None:
        with suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGINT)
        try:
            process.wait(timeout=8)
        except subprocess.TimeoutExpired:
            with suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGTERM)
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                with suppress(ProcessLookupError):
                    os.killpg(process.pid, signal.SIGKILL)
                process.wait()


def record(scene, launch):
    interrupted = False
    status = None

    def request_exit(_sig, _frame):
        nonlocal interrupted
        interrupted = True

    def update_status(message):
        nonlocal status
        status = message

    rclpy.init(args=[], signal_handler_options=SignalHandlerOptions.NO)
    node = rclpy.create_node("rgbd_recorder_cli")
    signals = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
    handlers = {sig: signal.signal(sig, request_exit) for sig in signals}
    try:
        client = node.create_client(EpisodeControl, "/episode_control")
        node.create_subscription(RecorderStatus, "/recorder_status", update_status, 10)
        if client.wait_for_service(timeout_sec=0.8):
            raise RuntimeError("当前 ROS 域已有采集后端，请在原来的入口结束后再从终端启动。")
        if interrupted:
            return
        with tempfile.TemporaryFile() as log:
            process = subprocess.Popen(launch, stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
            try:
                print("正在启动采集后端……", flush=True)
                deadline = time.monotonic() + 25
                while not client.wait_for_service(timeout_sec=0.3):
                    if interrupted:
                        return
                    if process.poll() is not None or time.monotonic() >= deadline:
                        raise RuntimeError("采集后端启动失败或未就绪")
                if interrupted:
                    return
                episode = call_recorder(node, client, "start", scene_code=scene, request_id=uuid.uuid4().hex)

                def current_status():
                    if status and Path(status.output_dir).name == episode.episode_id:
                        return status
                    return None

                try:
                    monitor_recording(node, process, current_status, lambda: interrupted)
                finally:
                    if process.poll() is None:
                        print("正在停止并保存……", flush=True)
                        result = call_recorder(node, client, "stop", episode_id=episode.episode_id)
                        if current_status() is None:
                            rclpy.spin_once(node, timeout_sec=0.5)
                        final_status = current_status()
                        location = final_status.output_dir if final_status else episode.episode_id
                        print(f"场次已保存，{result.saved_frames} 组 RGB-D · {location}", flush=True)
                        if result.saved_frames == 0:
                            print("本次未收到可保存的同步帧。", flush=True)
                        if final_status and final_status.last_error:
                            print(f"采集后端提示：{final_status.last_error}", file=sys.stderr)
            except (OSError, RuntimeError):
                log.seek(max(0, os.fstat(log.fileno()).st_size - 2400))
                print(log.read().decode(errors="replace").strip(), file=sys.stderr)
                raise
            finally:
                stop_launch(process)
    finally:
        node.destroy_node()
        rclpy.shutdown()
        for sig, handler in handlers.items():
            signal.signal(sig, handler)


def main():
    scene, *launch = sys.argv[1:]
    if scene not in SCENE_NAMES:
        print("无效场景编号，请使用 000、001、002 或 003。", file=sys.stderr)
        return 2
    try:
        if not confirm_start(scene):
            return 0
    except (EOFError, KeyboardInterrupt):
        print()
        return 0

    # Lock the workspace directory so two terminal sessions cannot launch at once.
    workspace = os.open(os.environ["RGBD_WORKSPACE"], os.O_RDONLY)
    try:
        try:
            fcntl.flock(workspace, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError("已有一个命令行采集会话在运行。") from None
        record(scene, launch)
    except (OSError, RuntimeError) as error:
        print(f"采集失败：{error}", file=sys.stderr)
        return 1
    finally:
        os.close(workspace)
    return 0


if __name__ == "__main__":
    sys.exit(main())
