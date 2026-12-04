from cv_bridge import CvBridge


class ImageConverter:
    def __init__(self):
        self.bridge = CvBridge()

    def color_msg_to_rgb(self, msg):
        # FoundationPose generally expects RGB numpy images.
        return self.bridge.imgmsg_to_cv2(msg, desired_encoding="rgb8")

    def depth_msg_to_raw(self, msg):
        return self.bridge.imgmsg_to_cv2(msg, desired_encoding="passthrough")