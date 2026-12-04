"""Start the existing RealSense driver, RGB-D recorder and recorder GUI."""
import os

from ament_index_python.packages import get_package_share_directory
from launch import LaunchDescription
from launch.actions import (DeclareLaunchArgument, ExecuteProcess,
                            IncludeLaunchDescription, RegisterEventHandler, EmitEvent)
from launch.conditions import IfCondition
from launch.event_handlers import OnProcessExit
from launch.events import Shutdown
from launch.launch_description_sources import PythonLaunchDescriptionSource
from launch.substitutions import FindExecutable, LaunchConfiguration
from launch_ros.actions import Node
from launch_ros.parameter_descriptions import ParameterValue
from rgbd_foundationpose_ros.utils.paths_current import SCENE_NAMES, default_output_dir


def generate_launch_description():
    share = get_package_share_directory("rgbd_foundationpose_ros")
    camera_share = get_package_share_directory("realsense2_camera")
    recorder_gui = ExecuteProcess(
        cmd=[FindExecutable(name="rqt"), "--force-discover", "--standalone",
             "rgbd_foundationpose_ros.rqt_rgbd_recorder_plugin.RQTRGBDRecorderPlugin"],
        condition=IfCondition(LaunchConfiguration("start_rqt")),
        output="screen")
    return LaunchDescription([
        DeclareLaunchArgument(
            "scene_code", default_value="", choices=["", *SCENE_NAMES],
            description="Default scene for rqt. Empty allows REST clients to select the scene each round."),
        DeclareLaunchArgument(
            "output_dir", default_value=default_output_dir(),
            description="Dataset parent directory; backend creates timestamp subdirectories."),
        DeclareLaunchArgument(
            "params_file", default_value=os.path.join(share, "config", "recorder_current.yaml"),
            description="Recorder ROS parameters."),
        DeclareLaunchArgument(
            "camera_config", default_value=os.path.join(share, "config", "realsense_current.yaml"),
            description="RealSense driver configuration."),
        DeclareLaunchArgument("start_camera", default_value="true",
                              description="Start RealSense; false reuses an existing driver."),
        DeclareLaunchArgument("start_rqt", default_value="false",
                              description="Open the RGB-D recorder plugin."),
        IncludeLaunchDescription(
            PythonLaunchDescriptionSource(os.path.join(camera_share, "launch", "rs_launch.py")),
            launch_arguments={
                "config_file": LaunchConfiguration("camera_config"),
                "align_depth.enable": "true",
                "colorizer.enable": "false",
            }.items(),
            condition=IfCondition(LaunchConfiguration("start_camera"))),
        Node(
            package="rgbd_foundationpose_ros",
            executable="rgbd_recorder_backend_node",
            name="rgbd_recorder_backend_node",
            parameters=[LaunchConfiguration("params_file"),
                        {"output_dir": LaunchConfiguration("output_dir"),
                         "scene_code": ParameterValue(LaunchConfiguration("scene_code"),
                                                      value_type=str)}],
            output="screen"),
        recorder_gui,
        RegisterEventHandler(OnProcessExit(
            target_action=recorder_gui,
            on_exit=[EmitEvent(event=Shutdown(reason="Recorder window closed"))])),
    ])
