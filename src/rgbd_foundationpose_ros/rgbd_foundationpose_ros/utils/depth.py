import numpy as np


def ros_depth_to_meters(
    depth_raw: np.ndarray,
    encoding: str,
    depth_scale: float = 0.001,
) -> np.ndarray:
    """
    Convert a ROS depth image to float32 meters.

    For RealSense ROS:
      16UC1: raw uint16 depth units.
             With default D400/D405 depth_scale ~= 0.001 m/unit,
             this behaves like millimeters.
      32FC1: float depth, usually already in meters.

    FoundationPose's Python API expects depth in meters.
    """
    if encoding == "16UC1":
        return depth_raw.astype(np.float32) * float(depth_scale)

    if encoding == "32FC1":
        return depth_raw.astype(np.float32)

    raise ValueError(f"Unsupported depth encoding for metric depth: {encoding}")


def depth_meters_to_foundationpose_uint16_mm(depth_m: np.ndarray) -> np.ndarray:
    """
    Convert metric depth in meters to uint16 millimeter PNG format.

    Use this only when saving a demo-style dataset to disk for FoundationPose's
    datareader/run_demo path, because the demo reader loads depth PNG and
    divides by 1e3 before passing it to the estimator.

    Do NOT use this conversion when directly calling:
      est.register(..., depth=...)
      est.track_one(..., depth=...)

    In direct API usage, pass float32 meters.
    """
    depth_mm = np.clip(depth_m * 1000.0, 0, 65535)
    return depth_mm.astype(np.uint16)