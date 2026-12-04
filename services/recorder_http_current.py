"""HTTP control and artifact access for one running ROS recorder."""
import argparse
from datetime import datetime, timezone
from functools import partial
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path, PurePosixPath
import re
import secrets
from tempfile import NamedTemporaryFile
import shutil
from threading import Condition, Event, Thread
from time import monotonic
from urllib.parse import parse_qs, quote, unquote, urlsplit

import cv2
from cv_bridge import CvBridge, CvBridgeError
import rclpy
from rclpy.executors import ExternalShutdownException
from rclpy.qos import QoSProfile, ReliabilityPolicy
from sensor_msgs.msg import Image
from rgbd_foundationpose_ros.srv import EpisodeControl
from rgbd_foundationpose_ros.utils.paths_current import SCENE_NAMES, capture_conditions, default_output_dir

from capture_store import episode_directories, episode_directory, episode_summary, read_record, write_record

ERRORS = {
    "busy": 409, "request_conflict": 409, "episode_mismatch": 409,
    "invalid_scene": 400, "invalid_operation": 400, "invalid_capture_conditions": 400,
    "device_config_error": 503, "capture_busy": 503, "storage_error": 500,
}
REQUEST_KEY = re.compile(r"[A-Za-z0-9._:-]{1,128}")


class ApiError(Exception):
    def __init__(self, status, code, message=""):
        super().__init__(message or code)
        self.status = status
        self.code = code


class RosRecorder:
    def __init__(self, node, service):
        self.client = node.create_client(EpisodeControl, service)

    def request(self, operation, **fields):
        if not self.client.service_is_ready():
            raise ApiError(503, "recorder_unavailable")
        request = EpisodeControl.Request(operation=operation, **fields)
        future = self.client.call_async(request)
        ready = Event()
        future.add_done_callback(lambda _: ready.set())
        if not ready.wait(5):
            future.cancel()
            raise ApiError(504, "recorder_timeout")
        reply = future.result()
        if not reply.success:
            raise ApiError(ERRORS.get(reply.error_code, 500), reply.error_code, reply.message)
        return {
            "episode_id": reply.episode_id or None,
            "scene_code": reply.scene_code or None,
            "state": ("recording" if reply.saved_frames else "starting") if reply.recording else "idle",
            "saved_frames": reply.saved_frames,
            "elapsed_sec": reply.elapsed_sec,
            "last_frame_age_sec": reply.last_frame_age_sec if reply.last_frame_age_sec >= 0 else None,
        }


class RgbPreview:
    """Keep one small JPEG while the HTTP preview has recently been requested."""

    WIDTH = 428
    HEIGHT = 240
    FPS = 15

    def __init__(self, node, topic):
        self.node = node
        self.topic = topic
        self.bridge = CvBridge()
        self.changed = Condition()
        self.requested_at = float("-inf")
        self.frame = None
        self.frame_id = 0
        self.frame_at = float("-inf")
        self.pending_image = None
        self.subscription = None
        self.timer = node.create_timer(1 / self.FPS, self.update_preview)

    def latest(self, after):
        with self.changed:
            self.requested_at = monotonic()
            if after == str(self.frame_id):
                self.changed.wait_for(lambda: after != str(self.frame_id), timeout=0.45)
            if self.frame is None or monotonic() - self.frame_at > 3:
                raise ApiError(503, "preview_unavailable")
            if after == str(self.frame_id):
                return None, self.frame_id
            return self.frame, self.frame_id

    def update_preview(self):
        with self.changed:
            watching = monotonic() - self.requested_at < 3
            if not watching:
                self.frame = None
        # Only ROS executor callbacks create or destroy the subscription.
        if not watching:
            if self.subscription is not None:
                self.node.destroy_subscription(self.subscription)
                self.subscription = None
                self.pending_image = None
            return
        if self.subscription is None:
            qos = QoSProfile(depth=1, reliability=ReliabilityPolicy.RELIABLE)
            self.subscription = self.node.create_subscription(Image, self.topic, self.on_image, qos)
        message, self.pending_image = self.pending_image, None
        if message is None:
            return
        try:
            image = self.bridge.imgmsg_to_cv2(message, desired_encoding="bgr8")
            height, width = image.shape[:2]
            scale = min(self.WIDTH / width, self.HEIGHT / height)
            size = (max(1, round(width * scale)), max(1, round(height * scale)))
            image = cv2.resize(image, size, interpolation=cv2.INTER_AREA)
            horizontal, vertical = self.WIDTH - size[0], self.HEIGHT - size[1]
            if horizontal or vertical:
                # Preserve the full sensor view when the capture aspect ratio differs.
                image = cv2.copyMakeBorder(image, vertical // 2, vertical - vertical // 2,
                                           horizontal // 2, horizontal - horizontal // 2,
                                           cv2.BORDER_CONSTANT)
            ok, jpeg = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, 70])
        except (CvBridgeError, ValueError, cv2.error) as exc:
            self.node.get_logger().warning(f"RGB preview encoding failed: {exc}", throttle_duration_sec=5)
            return
        if ok:
            with self.changed:
                self.frame = jpeg.tobytes()
                self.frame_id += 1
                self.frame_at = monotonic()
                self.changed.notify_all()

    def on_image(self, message):
        self.pending_image = message


class RecorderHandler(BaseHTTPRequestHandler):
    def __init__(self, *args, root, recorder, preview, token, device_id, web_dir, **kwargs):
        self.root = root
        self.recorder = recorder
        self.preview = preview
        self.token = token
        self.device_id = device_id
        self.web_dir = web_dir
        super().__init__(*args, **kwargs)

    def log_request(self, code="-", size="-"):
        if self.command == "GET":
            path = urlsplit(self.path).path
            if (path == "/v1/recorders" and code == HTTPStatus.OK
                    or path == "/v1/preview/rgb" and code in (200, 204, 503)):
                return
        super().log_request(code, size)

    def respond(self, status, data):
        raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        if status == 401:
            self.send_header("WWW-Authenticate", "Bearer")
        self.end_headers()
        self.wfile.write(raw)

    def body(self):
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 65536:
                raise ValueError
            body = json.loads(self.rfile.read(size))
        except (ValueError, UnicodeError) as exc:
            raise ApiError(400, "invalid_json") from exc
        if not isinstance(body, dict):
            raise ApiError(400, "invalid_json")
        return body

    def do_GET(self):
        self.dispatch("GET")

    def do_POST(self):
        self.dispatch("POST")

    def do_PATCH(self):
        self.dispatch("PATCH")

    def dispatch(self, method):
        try:
            path = urlsplit(self.path).path
            assets = {"/": ("index.html", "text/html"), "/app.js": ("app.js", "text/javascript"),
                      "/styles.css": ("styles.css", "text/css")}
            if method == "GET" and self.web_dir and path in assets:
                name, media = assets[path]
                return self.send_file(self.web_dir / name, media + "; charset=utf-8")
            if self.token:
                auth = self.headers.get("Authorization", "").encode()
                if not secrets.compare_digest(auth, ("Bearer " + self.token).encode()):
                    raise ApiError(401, "unauthorized")
            elif method in ("POST", "PATCH") and "Origin" in self.headers:
                host = self.headers.get("Host", "")
                if self.headers["Origin"] not in ("http://" + host, "https://" + host):
                    raise ApiError(403, "cross_origin_write")
            parts = unquote(urlsplit(self.path).path).strip("/").split("/")
            self.route(method, parts)
        except ApiError as exc:
            self.respond(exc.status, {"error": exc.code, "message": str(exc)})
        except FileNotFoundError:
            self.respond(404, {"error": "not_found"})
        except (BrokenPipeError, ConnectionResetError):
            pass
        except (OSError, ValueError) as exc:
            self.log_error("%s", exc)
            self.respond(500, {"error": "storage_error"})

    def finished(self, directory, summary):
        root = self.root
        return {
            "episode_id": directory.name,
            "scene_code": summary["scene_code"],
            "scene_name": summary.get("scene_name"),
            "sn": summary.get("sn"),
            "capture_date": summary.get("capture_date"),
            "capture_conditions": summary.get("capture_conditions", {}),
            "local_retention": read_record(root, ".retention", directory.name) or {},
            "storage_path": (Path(root.name) / directory.relative_to(root)).as_posix(),
            "started_at": summary.get("started_at"),
            "state": "completed" if summary.get("upload_ready") else "failed",
            "saved_frames": summary["saved_frames"],
            "elapsed_sec": summary["elapsed_sec"],
            "stop_reason": summary["stop_reason"],
            "last_error": summary.get("last_error") or None,
            "label": read_record(root, ".labels", directory.name),
            "upload": read_record(root, ".upload_state", directory.name),
        }

    def send_file(self, file, media):
        with file.open("rb") as source:
            self.send_response(200)
            self.send_header("Content-Type", media)
            self.send_header("Content-Length", str(file.stat().st_size))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            shutil.copyfileobj(source, self.wfile)

    def route(self, method, parts):
        if method == "GET" and parts == ["v1", "preview", "rgb"]:
            after = parse_qs(urlsplit(self.path).query).get("after", [None])[-1]
            jpeg, frame_id = self.preview.latest(after)
            self.send_response(204 if jpeg is None else 200)
            self.send_header("Cache-Control", "no-store")
            if jpeg is not None:
                self.send_header("Content-Type", "image/jpeg")
                self.send_header("Content-Length", str(len(jpeg)))
                self.send_header("X-RGBD-Preview-Frame", str(frame_id))
            self.end_headers()
            if jpeg is not None:
                self.wfile.write(jpeg)
            return
        if method == "GET" and parts == ["v1", "recorders"]:
            online = True
            try:
                status = self.recorder.request("status")
            except ApiError as exc:
                if exc.status not in (503, 504):
                    raise
                online, status = False, None
            self.respond(200, {"recorders": [{"device_id": self.device_id, "online": online,
                                              "status": status, "scenes": SCENE_NAMES, "auth_required": bool(self.token),
                                              "free_bytes": shutil.disk_usage(self.root).free}]})
            return
        if method == "GET" and parts == ["v1", "episodes"]:
            history = []
            directories = episode_directories(self.root)
            for directory in sorted(directories, key=lambda p: p.name[4:19], reverse=True):
                summary = episode_summary(directory)
                if summary:
                    history.append(self.finished(directory, summary))
                if len(history) == 100:
                    break
            self.respond(200, {"episodes": history})
            return
        if method == "POST" and parts == ["v1", "episodes"]:
            body = self.body()
            scene = body.get("scene_code")
            key = self.headers.get("Idempotency-Key", "")
            if not isinstance(scene, str) or scene not in SCENE_NAMES:
                raise ApiError(400, "invalid_scene")
            if not REQUEST_KEY.fullmatch(key):
                raise ApiError(400, "invalid_idempotency_key")
            try:
                conditions = capture_conditions(body.get("capture_conditions", {}))
            except ValueError as exc:
                raise ApiError(400, "invalid_capture_conditions", str(exc)) from exc
            active = self.recorder.request("start", scene_code=scene, request_id=key,
                                           capture_conditions_json=json.dumps(conditions, ensure_ascii=False))
            directory = episode_directory(self.root, active["episode_id"])
            summary = episode_summary(directory)
            if summary:
                self.respond(200, self.finished(directory, summary))
            else:
                self.respond(202, active)
            return
        if len(parts) < 3 or parts[:2] != ["v1", "episodes"]:
            raise ApiError(404, "not_found")
        directory = episode_directory(self.root, parts[2])
        summary = episode_summary(directory)
        tail = parts[3:]
        if method == "GET" and not tail:
            if summary:
                self.respond(200, self.finished(directory, summary))
                return
            active = self.recorder.request("status")
            if active["episode_id"] != directory.name or active["state"] == "idle":
                active = {"episode_id": directory.name, "state": "incomplete"}
            self.respond(200, active)
            return
        if method == "POST" and tail == ["stop"]:
            if not summary:
                self.recorder.request("stop", episode_id=directory.name)
                summary = episode_summary(directory)
            if not summary:
                raise ApiError(500, "seal_missing")
            self.respond(200, self.finished(directory, summary))
            return
        if method == "PATCH" and not tail:
            if not summary:
                raise ApiError(409, "episode_not_sealed")
            body = self.body()
            result, notes = body.get("result"), body.get("notes", "")
            if result not in ("success", "failed", "unknown") or not isinstance(notes, str):
                raise ApiError(400, "invalid_label")
            label = {"result": result, "notes": notes, "updated_at": datetime.now(timezone.utc).isoformat()}
            write_record(self.root, ".labels", directory.name, label)
            self.respond(200, self.finished(directory, summary))
            return
        if method == "GET" and tail[:1] == ["artifacts"]:
            if not summary:
                raise ApiError(409, "episode_not_sealed")
            if len(tail) == 1:
                files = []
                for file in sorted(directory.rglob("*")):
                    if file.is_file() and not file.is_symlink() and file.resolve().is_relative_to(directory):
                        name = file.relative_to(directory).as_posix()
                        files.append({"path": name, "size": file.stat().st_size,
                                      "url": f"/v1/episodes/{directory.name}/artifacts/{quote(name)}"})
                self.respond(200, {"files": files})
                return
            rel = PurePosixPath(*tail[1:])
            file = (directory / rel).resolve()
            if not file.is_relative_to(directory) or not file.is_file():
                raise FileNotFoundError(file)
            self.send_file(file, "application/octet-stream")
            return
        raise ApiError(404, "not_found")


def device_api_token():
    config = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "hmobot"
    path = config / "rgbd-api.token"
    if not path.exists():
        config.mkdir(parents=True, exist_ok=True, mode=0o700)
        with NamedTemporaryFile(mode="w", dir=config) as tmp:
            tmp.write(secrets.token_urlsafe(32) + "\n")
            tmp.flush()
            try:
                os.link(tmp.name, path)
            except FileExistsError:
                pass
    token = path.read_text(encoding="utf-8").strip()
    if not token:
        raise ValueError(f"Empty API token file: {path}")
    print(f"Device API token file: {path}", flush=True)
    return token


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", default=9527, type=int)
    parser.add_argument("--no-token", action="store_true", help="Allow clients to use the API without a bearer token")
    parser.add_argument("--data-dir", default=default_output_dir(), type=Path)
    parser.add_argument("--device-id", default=os.uname().nodename)
    parser.add_argument("--web-dir", type=Path, help="Optional directory containing index.html, app.js and styles.css")
    parser.add_argument("--ros-service", default="/episode_control")
    parser.add_argument("--color-topic", default="/camera/camera/color/image_raw",
                        help="ROS Image topic for the RGB preview")
    args = parser.parse_args()
    token = os.environ.get("RGBD_API_TOKEN", "")
    if args.no_token:
        token = ""
    elif args.host not in ("localhost", "127.0.0.1") and not token:
        token = device_api_token()
    web_dir = args.web_dir.expanduser().resolve() if args.web_dir else None
    if web_dir and not all((web_dir / name).is_file() for name in ("index.html", "app.js", "styles.css")):
        parser.error("--web-dir must contain index.html, app.js and styles.css")
    root = args.data_dir.expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    rclpy.init(args=[])
    node = rclpy.create_node("rgbd_capture_http")
    recorder = RosRecorder(node, args.ros_service)
    preview = RgbPreview(node, args.color_topic)
    def spin():
        try:
            rclpy.spin(node)
        except ExternalShutdownException:
            pass

    spinner = Thread(target=spin, daemon=True)
    spinner.start()
    try:
        handler = partial(RecorderHandler, root=root, recorder=recorder,
                          preview=preview, token=token, device_id=args.device_id, web_dir=web_dir)
        with ThreadingHTTPServer((args.host, args.port), handler) as server:
            print(f"Serving HTTP at {args.host}:{server.server_port}; data={root}", flush=True)
            server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        rclpy.try_shutdown()
        spinner.join()
        node.destroy_node()


if __name__ == "__main__":
    main()
