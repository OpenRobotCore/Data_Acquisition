from __future__ import annotations

import os
import json
import time
from datetime import datetime
from pathlib import Path

import cv2
import numpy as np
import rclpy
from rclpy.node import Node
from rclpy.executors import ExternalShutdownException
from rgbd_foundationpose_ros.msg import RecorderStatus

from rgbd_foundationpose_ros.srv import EpisodeControl, SaveFrame, SetRecording

from sensor_msgs.msg import Image, CameraInfo
from message_filters import Subscriber, ApproximateTimeSynchronizer


from .utils.episode_archive import check_recording_space, schedule_archive
from .utils.camera_info import camera_info_to_K
from .utils.activity import CaptureBusyError, CaptureGuard
from .utils.paths_current import (
    SCENE_NAMES, DeviceConfigError, capture_conditions, default_output_dir,
    load_device_config, new_session_path,
)
from .utils.ros_image import ImageConverter
from .utils.depth import ros_depth_to_meters, depth_meters_to_foundationpose_uint16_mm

def ros_stamp_to_sec(stamp) -> float:
    return float(stamp.sec) + float(stamp.nanosec) * 1e-9

class RGBDFrameSaverNode(Node):
    def __init__(self):
        super().__init__("rgbd_recorder_backend_node")

        self.declare_parameter("color_topic", "/camera/camera/color/image_raw")
        self.declare_parameter("depth_topic", "/camera/camera/aligned_depth_to_color/image_raw")
        self.declare_parameter("camera_info_topic", "/camera/camera/color/camera_info")
        self.declare_parameter("output_dir", default_output_dir())
        self.declare_parameter("scene_code", "")
        self.default_scene_code = self.get_parameter("scene_code").value
        if self.default_scene_code and self.default_scene_code not in SCENE_NAMES:
            raise ValueError("Set scene_code to 000, 001, 002 or 003.")
        self.scene_code = ""
        self.output_dir = None
        self.sealed = False
        self.write_failed = False
        self.start_requests = {}
        self.declare_parameter("depth_scale", 0.001)
        self.declare_parameter("save_every_n", 10)
        self.declare_parameter("save_period_sec", 0.33)  # Save every 0.33 seconds (3 FPS)
        self.save_period_sec = float(self.get_parameter("save_period_sec").value)

        self.declare_parameter("record_frame_limit", 0)
        self.record_frame_limit = int(self.get_parameter("record_frame_limit").value)
        if self.record_frame_limit < 0:
            raise ValueError("record_frame_limit must be >= 0")
        self.recorded_frames = 0
        self.last_auto_save_time = None

        self.color_topic = self.get_parameter("color_topic").value
        self.depth_topic = self.get_parameter("depth_topic").value
        self.camera_info_topic = self.get_parameter("camera_info_topic").value

        self.dataset_root = Path(os.path.expandvars(self.get_parameter("output_dir").value)).expanduser().resolve()
        self.capture_guard = CaptureGuard(self.dataset_root)

        self.depth_scale = float(self.get_parameter("depth_scale").value)
        self.save_every_n = int(self.get_parameter("save_every_n").value)

        self.converter = ImageConverter()
        self.camera_info = None
        self.latest_packet = None

        self.callback_count = 0
        self.saved_count = 0
        self.recording = False
        self.recording_started_mono = None
        self.recording_started_at = None
        self.completed_elapsed_sec = 0.0
        self.last_packet_mono = None
        self.last_error = ""
        self.stop_reason = ""
        self.last_saved_wall_time = None
        self.last_saved_color_stamp = None
        self.last_saved_depth_stamp = None

        self.create_subscription(CameraInfo, self.camera_info_topic, self.on_camera_info, 10)
        self.color_sub = Subscriber(self, Image, self.color_topic)
        self.depth_sub = Subscriber(self, Image, self.depth_topic)
        self.sync = ApproximateTimeSynchronizer([self.color_sub, self.depth_sub], queue_size=10, slop=0.04)
        self.sync.registerCallback(self.on_rgbd)

        self.save_service = self.create_service(
            SaveFrame,
            "save_one_frame",
            self.on_save_one_frame,
        )

        self.recording_service = self.create_service(
            SetRecording,
            "set_recording",
            self.on_set_recording,
        )

        self.episode_service = self.create_service(EpisodeControl, "episode_control", self.on_episode_control)
        self.status_pub = self.create_publisher(RecorderStatus, "recorder_status", 10)
        self.status_timer = self.create_timer(0.5, self.publish_status)

        self.get_logger().info("RGB-D recorder backend node started.")
        self.get_logger().info(f"color_topic={self.color_topic}")
        self.get_logger().info(f"depth_topic={self.depth_topic}")
        self.get_logger().info(f"camera_info_topic={self.camera_info_topic}")
        self.get_logger().info(f"dataset_root={self.dataset_root}")

    def open_episode(self, scene_code, conditions=None):
        if scene_code not in SCENE_NAMES:
            raise ValueError("Select a scene: 000, 001, 002 or 003.")
        sn, timezone, defaults = load_device_config()
        self.capture_guard.acquire()
        try:
            check_recording_space(self.dataset_root)
            path, created_at = new_session_path(self.dataset_root, scene_code, sn, timezone)
            created = []
            try:
                for folder in ("rgb", "depth", "meta"):
                    directory = path / folder
                    directory.mkdir()
                    created.append(directory)
            except OSError:
                for directory in created:
                    directory.rmdir()
                path.rmdir()
                raise
        except BaseException:
            self.capture_guard.release(finished=False)
            raise
        self.session_metadata = {
            "schema_version": 2,
            "sn": sn,
            "capture_date": created_at.strftime("%Y%m%d"),
            "capture_conditions": {**defaults, **(conditions or {})},
        }
        self.scene_code = scene_code
        self.output_dir = path
        self.sealed = False
        self.write_failed = False
        self.color_dir = path / "rgb"
        self.depth_dir = path / "depth"
        self.meta_dir = path / "meta"
        self.saved_count = 0
        self.recorded_frames = 0
        self.last_auto_save_time = None
        self.last_saved_wall_time = None
        self.last_saved_color_stamp = None
        self.last_saved_depth_stamp = None
        self.last_error = ""
        self.stop_reason = ""
        self.completed_elapsed_sec = 0.0
        self.recording_started_at = created_at
        self.recording_started_mono = time.monotonic()
        self.get_logger().info(f"Opened episode {path.name}")

    def start_episode(self, scene_code, conditions=None):
        self.open_episode(scene_code, conditions)
        self.recording = True

    def on_episode_control(self, request, response):
        response.success = True
        replay = None
        try:
            if request.operation == "start":
                try:
                    conditions = capture_conditions(json.loads(request.capture_conditions_json or "{}"))
                except ValueError as exc:
                    response.success, response.error_code = False, "invalid_capture_conditions"
                    response.message = str(exc)
                    self.publish_status()
                    return response
                previous = self.start_requests.get(request.request_id)
                if previous is not None:
                    if previous[1:] != (request.scene_code, conditions):
                        response.success, response.error_code = False, "request_conflict"
                    else:
                        replay = previous
                elif self.recording or (self.output_dir is not None and not self.sealed):
                    response.success, response.error_code = False, "busy"
                elif request.scene_code not in SCENE_NAMES:
                    response.success, response.error_code = False, "invalid_scene"
                else:
                    self.start_episode(request.scene_code, conditions)
                    if request.request_id:
                        self.start_requests[request.request_id] = (self.output_dir.name, self.scene_code, conditions)
            elif request.operation == "stop":
                if self.output_dir is None or request.episode_id != self.output_dir.name:
                    response.success, response.error_code = False, "episode_mismatch"
                elif not self.sealed:
                    self.finish_recording("user_stop")
            elif request.operation != "status":
                response.success, response.error_code = False, "invalid_operation"
        except DeviceConfigError as exc:
            response.success, response.error_code = False, "device_config_error"
            response.message = str(exc)
        except CaptureBusyError as exc:
            response.success, response.error_code = False, "capture_busy"
            response.message = str(exc)
        except Exception as exc:
            self.last_error = str(exc)
            response.success, response.error_code = False, "storage_error"
            response.message = str(exc)
        if replay is not None:
            response.episode_id, response.scene_code = replay[:2]
        elif self.output_dir is not None:
            response.episode_id, response.scene_code = self.output_dir.name, self.scene_code
        is_current = self.output_dir is not None and response.episode_id == self.output_dir.name
        response.recording = is_current and self.recording
        response.saved_frames = self.saved_count if is_current else 0
        response.elapsed_sec = self.elapsed_sec() if is_current else 0.0
        response.last_frame_age_sec = self.frame_age()
        self.publish_status()
        return response

    def frame_age(self):
        if self.last_packet_mono is None:
            return -1.0
        return time.monotonic() - self.last_packet_mono

    def on_camera_info(self, msg: CameraInfo):
        self.camera_info = msg

    def on_rgbd(self, color_msg: Image, depth_msg: Image):
        if self.camera_info is None:
            return

        try:
            rgb = self.converter.color_msg_to_rgb(color_msg)
            depth_raw = self.converter.depth_msg_to_raw(depth_msg)

            depth_m = ros_depth_to_meters(
                depth_raw,
                depth_msg.encoding,
                depth_scale=self.depth_scale,
            )

            K = camera_info_to_K(self.camera_info)

            self.latest_packet = {
                "rgb": rgb,
                "depth_raw": depth_raw,
                "depth_m": depth_m,
                "K": K,
                "color_msg": color_msg,
                "depth_msg": depth_msg,
                "time": time.time(),
            }
            self.callback_count += 1
            self.last_packet_mono = time.monotonic()

            # if self.recording and self.callback_count % self.save_every_n == 0:
            #     self.save_latest_frame()
            now = time.monotonic()

            if self.recording:
                if self.last_auto_save_time is None:
                    self.save_latest_frame()
                    self.last_auto_save_time = now
                elif now - self.last_auto_save_time >= self.save_period_sec:
                    self.save_latest_frame()
                    self.last_auto_save_time = now

        except Exception as e:
            self.last_error = str(e)
            self.get_logger().error(f"Error processing RGB-D frame: {e}")

    def on_save_one_frame(
        self,
        request: SaveFrame.Request,
        response: SaveFrame.Response,
    ) -> SaveFrame.Response:
        del request

        try:
            if self.latest_packet is None:
                raise RuntimeError("No RGB-D packet available to save.")
            if not self.recording:
                if self.output_dir is not None and not self.sealed:
                    raise RuntimeError("Finish the previous episode before saving a new one.")
                self.open_episode(self.default_scene_code or self.scene_code)
                try:
                    frame_index = self.save_latest_frame()
                except Exception as exc:
                    self.write_failed = True
                    self.last_error = str(exc)
                    self.finish_recording("single_frame_error")
                    raise
                else:
                    self.finish_recording("single_frame")
            else:
                frame_index = self.save_latest_frame()
            response.success = True
            response.message = f"Saved frame {frame_index:06d} to {self.output_dir}"
            response.frame_index = frame_index
        except Exception as exc:
            response.success = False
            response.message = str(exc)
            response.frame_index = -1

        return response

    def elapsed_sec(self):
        if self.recording and self.recording_started_mono is not None:
            return max(0.0, time.monotonic() - self.recording_started_mono)
        return self.completed_elapsed_sec

    def publish_status(self):
        if not rclpy.ok():
            return
        msg = RecorderStatus()
        msg.recording = self.recording
        msg.elapsed_sec = float(self.elapsed_sec())
        msg.saved_frames = self.saved_count
        msg.recorded_frames = self.recorded_frames
        msg.output_dir = str(self.output_dir) if self.output_dir is not None else str(self.dataset_root)
        msg.has_rgbd = self.latest_packet is not None
        msg.last_frame_age_sec = self.frame_age()
        msg.last_error = self.last_error
        msg.stop_reason = self.stop_reason
        self.status_pub.publish(msg)

    def finish_recording(self, reason):
        # Image and metadata writes are synchronous in this single-threaded node.
        # The stop service runs after the current frame has finished writing.
        if self.sealed:
            return
        self.completed_elapsed_sec = (
            time.monotonic() - self.recording_started_mono
            if self.recording_started_mono is not None else 0.0
        )
        self.recording = False
        self.stop_reason = reason
        summary = {
            **self.session_metadata,
            "episode_id": self.output_dir.name,
            "scene_code": self.scene_code,
            "scene_name": SCENE_NAMES[self.scene_code],
            "started_at": self.recording_started_at.isoformat(),
            "stopped_at": datetime.now(self.recording_started_at.tzinfo).isoformat(),
            "elapsed_sec": self.completed_elapsed_sec,
            "saved_frames": self.saved_count,
            "recorded_frames": self.recorded_frames,
            "output_dir": ".",
            "sealed": True,
            "upload_ready": self.saved_count > 0 and not self.write_failed and reason != "process_shutdown",
            "stop_reason": reason,
            "last_error": self.last_error,
        }
        temporary = self.output_dir / "session_summary.json.tmp"
        try:
            temporary.write_text(json.dumps(summary, indent=2), encoding="utf-8")
            temporary.replace(self.output_dir / "session_summary.json")
            self.sealed = True
        finally:
            self.release_capture_guard()
        if summary["upload_ready"]:
            try:
                schedule_archive(self.dataset_root, self.output_dir)
            except OSError as exc:
                self.get_logger().error(f"Episode saved. Background packaging will retry on upload: {exc}")
        self.publish_status()

    def release_capture_guard(self):
        try:
            self.capture_guard.release()
        except OSError as exc:
            self.get_logger().warning(f"Could not update capture idle time: {exc}")

    def on_set_recording(self, request, response):
        requested = bool(request.recording)
        try:
            if requested and not self.recording:
                if self.output_dir is not None and not self.sealed:
                    raise RuntimeError("Finish the previous episode before starting a new one.")
                self.start_episode(self.default_scene_code or self.scene_code)
            elif not requested and self.output_dir is not None and not self.sealed:
                self.finish_recording("user_stop")
            response.success = True
            response.message = (
                f"recording={self.recording}, saved_frames={self.saved_count}, "
                f"output_dir={self.output_dir}")
        except Exception as exc:
            self.last_error = str(exc)
            response.success = False
            response.message = f"Unable to complete request: {exc}"
        response.recording = self.recording
        self.publish_status()
        self.get_logger().info(response.message)
        return response

    def save_latest_frame(self)-> int:
        if self.latest_packet is None:
            raise RuntimeError("No RGB-D packet available to save.")

        if self.output_dir is None or self.sealed:
            raise RuntimeError("No writable episode.")
        previous_write_failed = self.write_failed
        self.write_failed = True
        packet = self.latest_packet

        rgb = packet["rgb"]
        depth_m = packet["depth_m"]
        K = packet["K"]
        color_msg = packet["color_msg"]
        depth_msg = packet["depth_msg"]

        now_wall = time.monotonic()
        color_stamp_sec = ros_stamp_to_sec(color_msg.header.stamp)
        depth_stamp_sec = ros_stamp_to_sec(depth_msg.header.stamp)

        if self.last_saved_wall_time is None:
            wall_dt = None
            color_dt = None
            depth_dt = None
        else:
            wall_dt = now_wall - self.last_saved_wall_time
            color_dt = color_stamp_sec - self.last_saved_color_stamp
            depth_dt = depth_stamp_sec - self.last_saved_depth_stamp

        depth_mm = depth_meters_to_foundationpose_uint16_mm(depth_m)

        idx = self.saved_count
        stem = f"{idx:06d}"

        rgb_path = self.color_dir / f"{stem}.png"
        depth_path = self.depth_dir / f"{stem}.png"
        meta_path = self.meta_dir / f"{stem}.json"
        K_path = self.meta_dir / f"{stem}_K.txt"

        if not cv2.imwrite(str(rgb_path), cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)):
            raise RuntimeError(f"Failed to write RGB image: {rgb_path}")
        if not cv2.imwrite(str(depth_path), depth_mm):
            raise RuntimeError(f"Failed to write depth image: {depth_path}")
        np.savetxt(str(K_path), K)

        valid = depth_m[depth_m > 0]
        if valid.size > 0:
            min_depth = float(valid.min())
            max_depth = float(valid.max())
            median_depth = float(np.median(valid))
        else:
            min_depth, max_depth, median_depth = 0.0, 0.0, 0.0

        metadata = {
            "episode_id": self.output_dir.name,
            "scene_code": self.scene_code,
            "scene_name": SCENE_NAMES[self.scene_code],
            "index": idx,
            "rgb_path": rgb_path.relative_to(self.output_dir).as_posix(),
            "depth_path": depth_path.relative_to(self.output_dir).as_posix(),
            "K_path": K_path.relative_to(self.output_dir).as_posix(),
            "color_encoding": color_msg.encoding,
            "depth_encoding": depth_msg.encoding,
            "depth_scale": self.depth_scale,
            "depth_saved_unit": "uint16 millimeters",
            "depth_for_foundationpose_api": "float32 meters",
            "color_frame_id": color_msg.header.frame_id,
            "depth_frame_id": depth_msg.header.frame_id,
            "color_stamp": {
                "sec": color_msg.header.stamp.sec,
                "nanosec": color_msg.header.stamp.nanosec,
            },
            "depth_stamp": {
                "sec": depth_msg.header.stamp.sec,
                "nanosec": depth_msg.header.stamp.nanosec,
            },
            "K": K.astype(float).tolist(),
            "depth_m_min_median_max": [min_depth, median_depth, max_depth],
            "rgb_shape": list(rgb.shape),
            "depth_shape": list(depth_mm.shape),
            "recording": self.recording,
        }

        with open(meta_path, "w", encoding="utf-8") as f:
            json.dump(metadata, f, indent=2)

        if wall_dt is None:
            dt_msg = "first saved frame"
        else:
            dt_msg = (
                f"dt_wall={wall_dt:.3f}s, "
                f"dt_color_stamp={color_dt:.3f}s, "
                f"dt_depth_stamp={depth_dt:.3f}s"
            )

        self.get_logger().info(
            f"Saved frame {stem}: "
            f"rgb={rgb.shape} {rgb.dtype}, "
            f"depth={depth_mm.shape} {depth_mm.dtype}, "
            f"depth_m_min/med/max=({min_depth:.3f}, {median_depth:.3f}, {max_depth:.3f}), "
            f"{dt_msg}"
)

        self.last_saved_wall_time = now_wall
        self.last_saved_color_stamp = color_stamp_sec
        self.last_saved_depth_stamp = depth_stamp_sec
        self.saved_count += 1
        self.write_failed = previous_write_failed
        self.last_error = ""
        if self.recording:
            self.recorded_frames += 1
            if self.record_frame_limit > 0 and self.recorded_frames >= self.record_frame_limit:
                self.finish_recording("frame_limit")
                self.get_logger().info(
                    f"RECORDING_COMPLETE: saved={self.recorded_frames}, "
                    f"limit={self.record_frame_limit}, output_dir={self.output_dir}; "
                    "saving stopped, preview remains active")

        return idx




def main():
    rclpy.init()
    node = RGBDFrameSaverNode()
    try:
        rclpy.spin(node)
    except (KeyboardInterrupt, ExternalShutdownException):
        pass
    finally:
        if node.output_dir is not None and not node.sealed:
            try:
                node.finish_recording("process_shutdown")
            except Exception as exc:
                print(f"Session summary could not be saved: {exc}")
        node.release_capture_guard()
        node.destroy_node()
        if rclpy.ok():
            rclpy.shutdown()
