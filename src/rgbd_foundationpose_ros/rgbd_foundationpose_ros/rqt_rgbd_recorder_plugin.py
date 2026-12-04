from __future__ import annotations

from typing import Any
import time

import cv2
import numpy as np
import rclpy

from .utils.ros_image import ImageConverter
from .utils.depth import ros_depth_to_meters

from rqt_gui_py.plugin import Plugin
from python_qt_binding.QtCore import Qt, QTimer, QEvent, QUrl
try:
    QT_ALIGN_CENTER = Qt.AlignmentFlag.AlignCenter
except AttributeError:
    QT_ALIGN_CENTER = Qt.AlignCenter

try:
    QT_SMOOTH_TRANSFORMATION = Qt.TransformationMode.SmoothTransformation
except AttributeError:
    QT_SMOOTH_TRANSFORMATION = Qt.SmoothTransformation

from python_qt_binding.QtGui import QImage, QPixmap, QDesktopServices

try:
    QIMAGE_FORMAT_RGB888 = QImage.Format.Format_RGB888
except AttributeError:
    QIMAGE_FORMAT_RGB888 = QImage.Format_RGB888

from python_qt_binding.QtWidgets import (
    QApplication,
    QWidget,
    QVBoxLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QLineEdit,
    QDoubleSpinBox,
    QCheckBox,
    QSpinBox,
    QMessageBox,
)

from sensor_msgs.msg import Image
from cv_bridge import CvBridge

from rgbd_foundationpose_ros.srv import SaveFrame, SetRecording
from rgbd_foundationpose_ros.msg import RecorderStatus

class RQTRGBDRecorderPlugin(Plugin):
    def __init__(self, context: Any) -> None:

        super().__init__(context)
        self.setObjectName("RQTRGBDRecorderPlugin")

        if not rclpy.ok():
            rclpy.init(args=None)

        self.node = rclpy.create_node("rqt_rgbd_recorder_plugin")

        self.bridge = CvBridge()
        self.latest_rgb = None
        self.latest_depth = None

        self.rgb_topic: str = "/camera/camera/color/image_raw"
        self.depth_topic: str = "/camera/camera/aligned_depth_to_color/image_raw"

        self.save_client = self.node.create_client(SaveFrame, "/save_one_frame")
        self.record_client = self.node.create_client(SetRecording, "/set_recording")

        self.is_recording = False
        self.backend_status = None
        self.pending_command = None
        self.duration_prompted = False
        self.prompt_open = False
        self.exit_after_stop = False
        self.allow_close = False
        self.status_received_mono = time.monotonic()
        self.converter = ImageConverter()
        self.status_sub = self.node.create_subscription(
            RecorderStatus, "/recorder_status", self.on_backend_status, 10)

        self.rgb_sub = self.node.create_subscription(
            Image,
            self.rgb_topic,
            self.on_rgb_image,
            10,
        )

        self.depth_sub = self.node.create_subscription(
            Image,
            self.depth_topic,
            self.on_depth_image,
            10,
        )

        self.widget = QWidget()
        self.widget.setWindowTitle("RGB-D FoundationPose Recorder")

        main_layout = QVBoxLayout()

        topic_layout = QVBoxLayout()

        self.rgb_topic_edit = QLineEdit(self.rgb_topic)
        self.depth_topic_edit = QLineEdit(self.depth_topic)

        topic_layout.addWidget(QLabel("RGB topic"))
        topic_layout.addWidget(self.rgb_topic_edit)
        topic_layout.addWidget(QLabel("Aligned depth topic"))
        topic_layout.addWidget(self.depth_topic_edit)

        main_layout.addLayout(topic_layout)

        image_layout = QHBoxLayout()

        self.rgb_label = QLabel("RGB preview")
        self.rgb_label.setAlignment(QT_ALIGN_CENTER)
        self.rgb_label.setMinimumSize(424, 240)

        self.depth_label = QLabel("Depth preview")
        self.depth_label.setAlignment(QT_ALIGN_CENTER)
        self.depth_label.setMinimumSize(424, 240)

        image_layout.addWidget(self.rgb_label)
        image_layout.addWidget(self.depth_label)

        main_layout.addLayout(image_layout)

        control_layout = QHBoxLayout()

        self.save_button = QPushButton("Save Frame")
        self.start_button = QPushButton("Start Recording")
        self.stop_button = QPushButton("Stop and Save")
        self.exit_button = QPushButton("Exit")
        self.folder_button = QPushButton("Open Data Folder")

        self.save_button.clicked.connect(self.on_save_clicked)
        self.start_button.clicked.connect(self.on_start_clicked)
        self.stop_button.clicked.connect(self.on_stop_clicked)
        self.exit_button.clicked.connect(self.on_exit_clicked)
        self.folder_button.clicked.connect(self.open_output_folder)

        control_layout.addWidget(self.save_button)
        control_layout.addWidget(self.start_button)
        control_layout.addWidget(self.stop_button)
        control_layout.addWidget(self.folder_button)
        control_layout.addWidget(self.exit_button)

        main_layout.addLayout(control_layout)

        setting_layout = QHBoxLayout()

        self.preview_max_depth_spin = QDoubleSpinBox()
        self.preview_max_depth_spin.setRange(0.1, 10.0)
        self.preview_max_depth_spin.setSingleStep(0.1)
        self.preview_max_depth_spin.setValue(2.0)

        self.spin_rate_hz = QSpinBox()
        self.spin_rate_hz.setRange(1, 60)
        self.spin_rate_hz.setValue(30)

        setting_layout.addWidget(QLabel("Preview max depth [m]"))
        setting_layout.addWidget(self.preview_max_depth_spin)
        setting_layout.addWidget(QLabel("GUI update Hz"))
        setting_layout.addWidget(self.spin_rate_hz)

        main_layout.addLayout(setting_layout)

        duration_layout = QHBoxLayout()
        self.duration_minutes_spin = QSpinBox()
        self.duration_minutes_spin.setRange(0, 1000000)
        self.duration_minutes_spin.setValue(5)
        self.duration_minutes_spin.setSuffix(" min")
        self.duration_seconds_spin = QSpinBox()
        self.duration_seconds_spin.setRange(0, 59)
        self.duration_seconds_spin.setSuffix(" sec")
        self.duration_unlimited = QCheckBox("No time limit")
        self.duration_unlimited.setChecked(True)
        for spin in (self.duration_minutes_spin, self.duration_seconds_spin):
            spin.valueChanged.connect(self.on_duration_changed)
            spin.setEnabled(False)
        self.duration_unlimited.toggled.connect(self.on_duration_limit_toggled)
        duration_layout.addWidget(QLabel("Remind after"))
        duration_layout.addWidget(self.duration_minutes_spin)
        duration_layout.addWidget(self.duration_seconds_spin)
        duration_layout.addWidget(self.duration_unlimited)
        main_layout.addLayout(duration_layout)
        self.recording_label = QLabel("Recording: waiting for backend status")
        self.elapsed_label = QLabel("Elapsed: 00:00:00 (0 min 0 sec)")
        self.frames_label = QLabel("Saved frames: 0")
        self.output_label = QLabel("Data folder: waiting for backend")
        self.output_label.setWordWrap(True)
        self.output_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        for label in (self.recording_label, self.elapsed_label,
                      self.frames_label, self.output_label):
            main_layout.addWidget(label)
        self.status_label = QLabel("Status: waiting for frames")
        self.status_label.setWordWrap(True)
        main_layout.addWidget(self.status_label)

        self.widget.setLayout(main_layout)

        context.add_widget(self.widget)
        QApplication.instance().installEventFilter(self)
        self.update_buttons()

        self.timer = QTimer()
        self.timer.timeout.connect(self.on_timer)
        self.timer.start(int(1000 / self.spin_rate_hz.value()))

    def on_rgb_image(self, color_msg: Image) -> None:
        try:
            self.latest_rgb = self.converter.color_msg_to_rgb(color_msg)
        except Exception as exc:
            self.status_label.setText(f"RGB conversion error: {exc}")

    def on_depth_image(self, depth_msg: Image) -> None:
        try:
            depth_raw = self.converter.depth_msg_to_raw(depth_msg)

            depth_m = ros_depth_to_meters(
                depth_raw,
                depth_msg.encoding,
                depth_scale=0.001,  # Assuming depth is in uint16 millimeters
            )
            self.latest_depth = depth_m

        except Exception as exc:
            self.status_label.setText(f"Depth conversion error: {exc}")

    def on_timer(self) -> None:
        if not rclpy.ok():
            return
        rclpy.spin_once(self.node, timeout_sec=0.0)
        self.update_session_display()

        interval_ms = int(1000 / max(1, self.spin_rate_hz.value()))
        if self.timer.interval() != interval_ms:
            self.timer.setInterval(interval_ms)

        if self.latest_rgb is not None:
            self.rgb_label.setPixmap(self.numpy_rgb_to_pixmap(self.latest_rgb, width=424))

        if self.latest_depth is not None:
            depth_preview = self.make_depth_preview(self.latest_depth)
            self.depth_label.setPixmap(self.numpy_bgr_to_pixmap(depth_preview, width=424))

    def on_save_clicked(self) -> None:
        if not self.save_client.wait_for_service(timeout_sec=0.2):
            self.show_error("Service /save_one_frame is not available.")
            return

        request = SaveFrame.Request()
        future = self.save_client.call_async(request)
        future.add_done_callback(self.on_save_response)

    def on_backend_status(self, msg):
        self.backend_status = msg
        self.status_received_mono = time.monotonic()
        self.is_recording = msg.recording
        self.update_session_display()
        self.update_buttons()

    def update_buttons(self):
        ready = self.backend_status is not None and self.pending_command is None
        self.start_button.setEnabled(ready and not self.is_recording)
        self.stop_button.setEnabled(ready and self.is_recording)
        self.save_button.setEnabled(ready)
        self.folder_button.setEnabled(self.backend_status is not None)

    def update_session_display(self):
        msg = self.backend_status
        if msg is None:
            return
        elapsed = msg.elapsed_sec
        if msg.recording:
            elapsed += max(0.0, time.monotonic() - self.status_received_mono)
        seconds = int(elapsed)
        self.elapsed_label.setText(
            f"Elapsed: {seconds // 3600:02d}:{seconds // 60 % 60:02d}:"
            f"{seconds % 60:02d} ({seconds // 60} min {seconds % 60} sec)")
        state = "RECORDING" if msg.recording else "STOPPED / NOT RECORDING"
        if msg.recording and (not msg.has_rgbd or msg.last_frame_age_sec > 2.0):
            state += " - waiting for RGB-D frames"
        self.recording_label.setText("Recording: " + state)
        self.recording_label.setStyleSheet(
            "font-weight: bold; color: #18833b;" if msg.recording else "font-weight: bold;")
        self.frames_label.setText(
            f"Saved frames: {msg.saved_frames} | Recorded this session: {msg.recorded_frames}")
        self.output_label.setText("Data folder: " + msg.output_dir)
        if msg.last_error:
            self.status_label.setText("Save error: " + msg.last_error)
        elif msg.stop_reason == "frame_limit":
            self.status_label.setText("Frame limit reached. Recording stopped; saved data retained.")
        target = self.duration_seconds()
        if (msg.recording and target > 0 and elapsed >= target
                and not self.duration_prompted and not self.prompt_open
                and self.pending_command is None):
            self.duration_prompted = True
            QTimer.singleShot(0, self.on_duration_reached)

    def duration_seconds(self):
        if self.duration_unlimited.isChecked():
            return 0
        return self.duration_minutes_spin.value() * 60 + self.duration_seconds_spin.value()

    def on_duration_limit_toggled(self, unlimited):
        self.duration_minutes_spin.setEnabled(not unlimited)
        self.duration_seconds_spin.setEnabled(not unlimited)
        self.duration_prompted = False

    def on_duration_changed(self, _value):
        self.duration_prompted = False

    def on_duration_reached(self):
        if self.is_recording:
            self.confirm_stop("The requested duration has been reached. Stop and save now?")

    def on_start_clicked(self):
        self.duration_prompted = False
        self.call_set_recording(True)

    def on_stop_clicked(self):
        self.confirm_stop("Stop recording now and keep all saved data?")

    def confirm_stop(self, text, exiting=False):
        if self.prompt_open or self.pending_command is not None:
            return
        self.prompt_open = True
        try:
            answer = QMessageBox.question(
                self.widget, "Stop and Save" if not exiting else "Save and Exit",
                text + "\nYes: stop and save. No: continue recording.",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        finally:
            self.prompt_open = False
        if answer == QMessageBox.Yes:
            self.exit_after_stop = exiting
            self.call_set_recording(False)
        else:
            self.status_label.setText("Recording continues. Data is saved as frames arrive.")

    def on_exit_clicked(self):
        self.widget.window().close()

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Close and watched is self.widget.window():
            if self.allow_close:
                return False
            if self.pending_command is not None:
                self.status_label.setText("Waiting for the current recorder request to finish.")
                event.ignore()
                return True
            if self.is_recording:
                event.ignore()
                self.confirm_stop("Recording is active. Stop, save and close the window?", exiting=True)
                return True
        return super().eventFilter(watched, event)

    def open_output_folder(self):
        if self.backend_status is not None:
            QDesktopServices.openUrl(QUrl.fromLocalFile(self.backend_status.output_dir))

    def call_set_recording(self, recording):
        if self.pending_command is not None:
            return
        if not self.record_client.wait_for_service(timeout_sec=0.2):
            self.exit_after_stop = False
            self.show_error("Service /set_recording is not available. Stop was not confirmed.")
            return
        self.pending_command = recording
        self.update_buttons()
        self.status_label.setText("Starting recording..." if recording else "Stopping and saving...")
        request = SetRecording.Request()
        request.recording = recording
        future = self.record_client.call_async(request)
        future.add_done_callback(self.on_recording_response)

    def on_save_response(self, future):
        try:
            response = future.result()
            self.status_label.setText(response.message)
            if not response.success:
                self.show_error(response.message)
        except Exception as exc:
            self.show_error(f"Save service failed: {exc}")

    def on_recording_response(self, future):
        self.pending_command = None
        try:
            response = future.result()
            self.is_recording = response.recording
            self.status_label.setText(response.message)
            if not response.success:
                self.exit_after_stop = False
                self.show_error(response.message)
            elif not response.recording:
                self.status_label.setText("Stopped and saved. " + response.message)
                if self.exit_after_stop:
                    self.exit_after_stop = False
                    self.allow_close = True
                    QTimer.singleShot(0, self.widget.window().close)
        except Exception as exc:
            self.exit_after_stop = False
            self.show_error(f"Recording service failed: {exc}")
        self.update_buttons()

    def make_depth_preview(self, depth_m: np.ndarray) -> np.ndarray:
        max_depth = float(self.preview_max_depth_spin.value())

        depth = depth_m.copy()
        depth[~np.isfinite(depth)] = 0.0
        depth = np.clip(depth, 0.0, max_depth)

        depth_u8 = (depth / max_depth * 255.0).astype(np.uint8)
        depth_u8[depth_m <= 0] = 0

        return cv2.applyColorMap(depth_u8, cv2.COLORMAP_JET)

    def numpy_rgb_to_pixmap(self, image_rgb: np.ndarray, width: int) -> QPixmap:
        h, w, _ = image_rgb.shape
        qimage = QImage(
            image_rgb.data,
            w,
            h,
            3 * w,
            QIMAGE_FORMAT_RGB888,
        )
        pixmap = QPixmap.fromImage(qimage.copy())
        return pixmap.scaledToWidth(width, QT_SMOOTH_TRANSFORMATION )

    def numpy_bgr_to_pixmap(self, image_bgr: np.ndarray, width: int) -> QPixmap:
        image_rgb = cv2.cvtColor(image_bgr, cv2.COLOR_BGR2RGB)
        return self.numpy_rgb_to_pixmap(image_rgb, width)

    def show_error(self, text: str) -> None:
        self.status_label.setText(text)
        QTimer.singleShot(0, lambda: QMessageBox.warning(self.widget, "RGB-D Recorder", text))

    def shutdown_plugin(self) -> None:
        self.timer.stop()
        QApplication.instance().removeEventFilter(self)
        # UI close already waits for a successful stop response. Plugin unload or
        # application shutdown also asks the backend to finish the active session.
        if self.is_recording and rclpy.ok() and self.record_client.service_is_ready():
            request = SetRecording.Request()
            request.recording = False
            future = self.record_client.call_async(request)
            rclpy.spin_until_future_complete(self.node, future, timeout_sec=2.0)
        self.node.destroy_node()

    def save_settings(self, plugin_settings: Any, instance_settings: Any) -> None:
        del plugin_settings
        instance_settings.set_value("rgb_topic", self.rgb_topic_edit.text())
        instance_settings.set_value("depth_topic", self.depth_topic_edit.text())
        instance_settings.set_value("duration_minutes", self.duration_seconds() / 60.0)
        instance_settings.set_value("duration_minutes_whole", self.duration_minutes_spin.value())
        instance_settings.set_value("duration_seconds", self.duration_seconds_spin.value())
        instance_settings.set_value("duration_unlimited", self.duration_unlimited.isChecked())

    def restore_settings(self, plugin_settings: Any, instance_settings: Any) -> None:
        del plugin_settings
        rgb_topic = instance_settings.value("rgb_topic", self.rgb_topic)
        depth_topic = instance_settings.value("depth_topic", self.depth_topic)

        self.rgb_topic_edit.setText(str(rgb_topic))
        self.depth_topic_edit.setText(str(depth_topic))
        old_seconds = round(float(instance_settings.value("duration_minutes", 0.0)) * 60)
        self.duration_minutes_spin.setValue(int(instance_settings.value(
            "duration_minutes_whole", old_seconds // 60 if old_seconds else 5)))
        self.duration_seconds_spin.setValue(int(instance_settings.value(
            "duration_seconds", old_seconds % 60)))
        unlimited = instance_settings.value("duration_unlimited", old_seconds == 0)
        if isinstance(unlimited, str):
            unlimited = unlimited.lower() in ("true", "1", "yes")
        self.duration_unlimited.setChecked(bool(unlimited))
