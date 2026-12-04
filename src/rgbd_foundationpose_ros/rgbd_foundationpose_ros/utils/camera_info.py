import numpy as np
from sensor_msgs.msg import CameraInfo


def camera_info_to_K(msg: CameraInfo) -> np.ndarray:
    """Convert ROS CameraInfo.K to 3x3 numpy camera intrinsic matrix."""
    K = np.array(msg.k, dtype=np.float64).reshape(3, 3)
    return K


def camera_info_summary(msg: CameraInfo) -> str:
    K = camera_info_to_K(msg)
    return (
        f"width={msg.width}, height={msg.height}, "
        f"fx={K[0,0]:.2f}, fy={K[1,1]:.2f}, "
        f"cx={K[0,2]:.2f}, cy={K[1,2]:.2f}, "
        f"distortion_model={msg.distortion_model}"
    )