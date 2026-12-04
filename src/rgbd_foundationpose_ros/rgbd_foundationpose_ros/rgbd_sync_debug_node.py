import rclpy
from rclpy.node import Node

from sensor_msgs.msg import Image, CameraInfo
from message_filters import Subscriber, ApproximateTimeSynchronizer

from .utils.camera_info import camera_info_to_K, camera_info_summary
from .utils.ros_image import ImageConverter
from .utils.depth import ros_depth_to_meters

class RGBDSyncDebugNode(Node):
    def __init__(self):
        super().__init__("rgbd_sync_debug_node")

        self.declare_parameter("color_topic", "/camera/camera/color/image_raw")
        self.declare_parameter("depth_topic", "/camera/camera/aligned_depth_to_color/image_raw")
        self.declare_parameter("camera_info_topic", "/camera/camera/color/camera_info")
        self.declare_parameter("approximate_sync_slop", 0.05)
        self.declare_parameter("queue_size", 10)

        self.color_topic = self.get_parameter("color_topic").value
        self.depth_topic = self.get_parameter("depth_topic").value
        self.camera_info_topic = self.get_parameter("camera_info_topic").value
        self.slop = float(self.get_parameter("approximate_sync_slop").value)
        self.queue_size = int(self.get_parameter("queue_size").value)

        self.converter = ImageConverter()
        self.camera_info = None
        self.frame_count = 0

        self.create_subscription(CameraInfo, self.camera_info_topic, self.on_camera_info, 10)

        self.color_sub = Subscriber(self, Image, self.color_topic)
        self.depth_sub = Subscriber(self, Image, self.depth_topic)

        self.sync = ApproximateTimeSynchronizer(
            [self.color_sub, self.depth_sub],
            queue_size=self.queue_size,
            slop=self.slop,
        )

        self.sync.registerCallback(self.on_rgbd)

        self.get_logger().info(f"RGB-D sync debug node initialied.")
        self.get_logger().info(f"Color topic: {self.color_topic}")
        self.get_logger().info(f"Depth topic: {self.depth_topic}")
        self.get_logger().info(f"Camera info topic: {self.camera_info_topic}")

    def on_camera_info(self, msg: CameraInfo):
        self.camera_info = msg

    def on_rgbd(self, color_msg: Image, depth_msg: Image):
        if self.camera_info is None:
            self.get_logger().warning("Camera info not received yet. Skipping frame.")
            return

        color = self.converter.color_msg_to_rgb(color_msg)
        depth_raw = self.converter.depth_msg_to_raw(depth_msg)
        depth_m = ros_depth_to_meters(depth_raw, encoding=depth_msg.encoding)
        K = camera_info_to_K(self.camera_info)

        self.frame_count += 1
        if self.frame_count % 30 == 0:
            valid_d = depth_m[depth_m > 0]
            if valid_d.size > 0:
                min_depth = valid_d.min()
                max_depth = valid_d.max()
                median_depth = float(__import__("numpy").median(valid_d))
            else:
                min_depth, max_depth, median_depth = 0, 0, 0

            self.get_logger().info(
                f"RGB {color.shape}, {color.dtype}; \n"
                f"Depth {depth_raw.shape}, {depth_raw.dtype}, {depth_msg.encoding}; \n"
                f"Depth stats - min: {min_depth:.3f} m, max: {max_depth:.3f} m, median: {median_depth:.3f} m\n"
                f"K = {K.tolist()}\n"
                f"camera_info_summary = {camera_info_summary(self.camera_info)} \n"
            )


def main():
    rclpy.init()
    node = RGBDSyncDebugNode()
    rclpy.spin(node)
    node.destroy_node()
    rclpy.shutdown()
