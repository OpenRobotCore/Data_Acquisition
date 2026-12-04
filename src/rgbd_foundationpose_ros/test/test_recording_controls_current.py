"""Recorder lifecycle and GUI confirmation regressions; no camera is required."""
import json
import os
import re
from concurrent.futures import Future

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import numpy as np
import pytest
import rclpy
from cv_bridge import CvBridge
from python_qt_binding.QtCore import QObject
from python_qt_binding.QtGui import QCloseEvent
from python_qt_binding.QtWidgets import QApplication, QMessageBox
from sensor_msgs.msg import CameraInfo

from rgbd_foundationpose_ros.msg import RecorderStatus
from rgbd_foundationpose_ros.srv import EpisodeControl, SaveFrame, SetRecording
from rgbd_foundationpose_ros.utils.activity import capture_active, state_directory
from rgbd_foundationpose_ros.rgbd_recorder_backend_node import RGBDFrameSaverNode
from rgbd_foundationpose_ros.rqt_rgbd_recorder_plugin import RQTRGBDRecorderPlugin


@pytest.fixture
def backend(tmp_path, request, monkeypatch):
    scene_code = getattr(request, 'param', '002')
    device = tmp_path / 'device.json'
    device.write_text(json.dumps({'sn': 'SN001', 'capture_conditions': {'lighting': 'ambient'}}))
    monkeypatch.setenv('RGBD_DEVICE_CONFIG', str(device))
    rclpy.init(args=['--ros-args', '-p', f'output_dir:={tmp_path}',
                     '-p', f"scene_code:='{scene_code}'"])
    node = RGBDFrameSaverNode()
    yield node
    node.release_capture_guard()
    node.destroy_node()
    rclpy.shutdown()


def set_recording(node, value):
    req = SetRecording.Request()
    req.recording = value
    return node.on_set_recording(req, SetRecording.Response())


def send_frame(node, stamp=1):
    info = CameraInfo()
    info.k = [100.0, 0.0, 3.0, 0.0, 100.0, 2.0, 0.0, 0.0, 1.0]
    node.on_camera_info(info)
    bridge = CvBridge()
    rgb = bridge.cv2_to_imgmsg(np.full((4, 6, 3), 120, np.uint8), 'rgb8')
    depth = bridge.cv2_to_imgmsg(np.full((4, 6), 500, np.uint16), '16UC1')
    rgb.header.stamp.sec = depth.header.stamp.sec = stamp
    node.on_rgbd(rgb, depth)


@pytest.mark.parametrize('backend', ['000', '001', '002', '003'], indirect=True)
def test_stop_preserves_saved_frames_and_summary(backend):
    assert set_recording(backend, True).recording
    assert capture_active(state_directory(backend.dataset_root))
    backend.recording_started_mono -= 65.0
    send_frame(backend)
    result = set_recording(backend, False)
    assert result.success and not result.recording
    assert not capture_active(state_directory(backend.dataset_root))
    directory = backend.output_dir
    summary = json.loads((directory / 'session_summary.json').read_text())
    assert summary['saved_frames'] == summary['recorded_frames'] == 1
    name_pattern = rf'{backend.scene_code}_\d{{8}}_\d{{6}}_SN001'
    assert re.fullmatch(name_pattern, directory.name)
    assert directory.relative_to(backend.dataset_root).parts == (
        backend.scene_code, summary['capture_date'], directory.name)
    assert summary['sn'] == 'SN001' and summary['capture_conditions'] == {'lighting': 'ambient'}
    frame = json.loads((directory / 'meta/000000.json').read_text())
    assert frame['scene_code'] == summary['scene_code'] == backend.scene_code
    assert frame['episode_id'] == summary['episode_id'] == directory.name
    assert frame['rgb_path'] == 'rgb/000000.png'
    assert summary['sealed'] and summary['upload_ready']
    assert summary['elapsed_sec'] >= 65.0
    assert summary['stop_reason'] == 'user_stop'
    assert len(list((directory / 'rgb').glob('*.png'))) == 1
    assert len(list((directory / 'depth').glob('*.png'))) == 1
    assert len(list((directory / 'meta').glob('*'))) == 2
    send_frame(backend, 2)
    assert backend.saved_count == 1
    set_recording(backend, True)
    assert backend.output_dir != directory
    assert re.fullmatch(name_pattern, backend.output_dir.name)
    assert backend.saved_count == 0


def test_no_frames_are_not_reported_as_saved(backend):
    response = backend.on_save_one_frame(SaveFrame.Request(), SaveFrame.Response())
    assert not response.success and response.frame_index == -1
    set_recording(backend, True)
    assert set_recording(backend, False).success
    summary = json.loads((backend.output_dir / 'session_summary.json').read_text())
    assert summary['saved_frames'] == 0
    assert summary['sealed'] and not summary['upload_ready']


def test_existing_frame_limit_updates_status_and_summary(backend):
    backend.record_frame_limit = 1
    set_recording(backend, True)
    send_frame(backend)
    assert not backend.recording
    assert backend.stop_reason == 'frame_limit'
    assert json.loads((backend.output_dir / 'session_summary.json').read_text())['recorded_frames'] == 1


def test_summary_failure_does_not_claim_success(backend, monkeypatch):
    set_recording(backend, True)
    monkeypatch.setattr(type(backend.output_dir), 'write_text',
                        lambda *a, **k: (_ for _ in ()).throw(OSError('disk full')))
    response = set_recording(backend, False)
    assert not response.success and not response.recording
    assert 'disk full' in response.message
    assert not capture_active(state_directory(backend.dataset_root))


def control(backend, **fields):
    return backend.on_episode_control(EpisodeControl.Request(**fields), EpisodeControl.Response())


def test_api_switches_scene_and_keeps_sealed_capture_immutable(backend):
    args = dict(operation='start', scene_code='000', request_id='first')
    first = control(backend, **args, capture_conditions_json='{"camera_distance_mm":300}')
    assert first.success and first.episode_id.startswith('000_')
    again = control(backend, **args, capture_conditions_json='{"camera_distance_mm":300}')
    assert again.success and first.episode_id == again.episode_id
    assert control(backend, **args).error_code == 'request_conflict'
    busy = control(backend, operation='start', scene_code='002', request_id='second')
    assert busy.error_code == 'busy'
    send_frame(backend)
    assert control(backend, operation='stop', episode_id=first.episode_id).success
    previous = backend.output_dir
    summary = (previous / 'session_summary.json').read_bytes()
    assert json.loads(summary)['capture_conditions'] == {'lighting': 'ambient', 'camera_distance_mm': 300}
    retry = control(backend, operation='stop', episode_id=first.episode_id)
    assert retry.success
    send_frame(backend, 2)
    assert backend.on_save_one_frame(SaveFrame.Request(), SaveFrame.Response()).success
    assert backend.output_dir != previous and (previous / 'session_summary.json').read_bytes() == summary
    assert len(list((previous / 'rgb').glob('*.png'))) == 1
    second = control(backend, operation='start', scene_code='003', request_id='second')
    assert second.success and second.episode_id.startswith('003_')
    assert control(backend, operation='stop', episode_id=first.episode_id).error_code == 'episode_mismatch'
    assert backend.recording


class Context(QObject):
    def add_widget(self, widget):
        self.widget = widget


@pytest.fixture
def gui():
    app = QApplication.instance() or QApplication([])
    rclpy.init(args=[])
    context = Context()
    plugin = RQTRGBDRecorderPlugin(context)
    plugin.timer.stop()
    yield plugin, app
    plugin.is_recording = False
    plugin.allow_close = True
    plugin.shutdown_plugin()
    plugin.widget.close()
    plugin.deleteLater()
    app.processEvents()
    rclpy.shutdown()


def running_status(plugin, elapsed=0):
    msg = RecorderStatus()
    msg.recording = True
    msg.elapsed_sec = float(elapsed)
    msg.has_rgbd = True
    msg.last_frame_age_sec = 0.1
    msg.saved_frames = msg.recorded_frames = 12
    msg.output_dir = '/tmp/example_recording'
    plugin.on_backend_status(msg)


def test_duration_prompts_once_and_no_keeps_recording(gui, monkeypatch):
    plugin, app = gui
    questions, requests = [], []
    monkeypatch.setattr(QMessageBox, 'question', lambda *a: questions.append(a) or QMessageBox.No)
    monkeypatch.setattr(plugin, 'call_set_recording', requests.append)
    plugin.duration_unlimited.setChecked(False)
    plugin.duration_minutes_spin.setValue(1)
    running_status(plugin, 61)
    app.processEvents()
    assert len(questions) == 1 and requests == [] and plugin.is_recording
    running_status(plugin, 62)
    app.processEvents()
    assert len(questions) == 1
    assert '00:01:02' in plugin.elapsed_label.text()


def test_stop_yes_requests_stop_and_unlimited_never_prompts(gui, monkeypatch):
    plugin, app = gui
    questions, requests = [], []
    monkeypatch.setattr(QMessageBox, 'question', lambda *a: questions.append(a) or QMessageBox.Yes)
    monkeypatch.setattr(plugin, 'call_set_recording', requests.append)
    running_status(plugin, 7200)
    app.processEvents()
    assert questions == []
    plugin.on_stop_clicked()
    assert requests == [False]


def test_close_cancel_and_confirm_wait_for_success(gui, monkeypatch):
    plugin, app = gui
    running_status(plugin)
    requests = []
    monkeypatch.setattr(plugin, 'call_set_recording', requests.append)
    monkeypatch.setattr(QMessageBox, 'question', lambda *a: QMessageBox.No)
    event = QCloseEvent()
    assert plugin.eventFilter(plugin.widget.window(), event)
    assert not event.isAccepted() and not requests and not plugin.allow_close
    monkeypatch.setattr(QMessageBox, 'question', lambda *a: QMessageBox.Yes)
    assert plugin.eventFilter(plugin.widget.window(), QCloseEvent())
    assert requests == [False] and plugin.exit_after_stop and not plugin.allow_close
    future = Future()
    response = SetRecording.Response()
    response.success = True
    response.recording = False
    future.set_result(response)
    plugin.on_recording_response(future)
    assert plugin.allow_close
    app.processEvents()


def test_explicit_minutes_seconds_and_legacy_settings(gui):
    plugin, app = gui
    plugin.duration_unlimited.setChecked(False)
    plugin.duration_minutes_spin.setValue(2)
    plugin.duration_seconds_spin.setValue(30)
    assert plugin.duration_seconds() == 150
    plugin.duration_unlimited.setChecked(True)
    assert plugin.duration_seconds() == 0

    class Settings:
        def value(self, key, default=None):
            return {'duration_minutes': 2.5}.get(key, default)

    plugin.restore_settings(None, Settings())
    assert not plugin.duration_unlimited.isChecked()
    assert plugin.duration_minutes_spin.value() == 2
    assert plugin.duration_seconds_spin.value() == 30
    assert plugin.duration_seconds() == 150


def test_portable_output_defaults(tmp_path, monkeypatch):
    from rgbd_foundationpose_ros.utils.paths_current import default_output_dir
    monkeypatch.delenv('RGBD_WORKSPACE', raising=False)
    monkeypatch.delenv('RGBD_OUTPUT_DIR', raising=False)
    monkeypatch.setenv('HOME', str(tmp_path / 'recipient'))
    assert default_output_dir() == str(tmp_path / 'recipient' / 'rgbd_recordings')
    monkeypatch.setenv('RGBD_WORKSPACE', str(tmp_path / 'other workspace'))
    assert default_output_dir() == str(tmp_path / 'other workspace' / 'data')
    monkeypatch.setenv('RGBD_OUTPUT_DIR', '$HOME/custom_data')
    assert default_output_dir() == str(tmp_path / 'recipient' / 'custom_data')
