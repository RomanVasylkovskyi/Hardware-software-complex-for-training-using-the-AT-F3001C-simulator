"""
Runway geometry from a segmentation mask (pure NumPy, no model dependency).

Input: binary mask of the runway surface in the cockpit camera image (H x W), as produced by a
YOLO11 segmentation model for the class "runway".

Method:
1. For every image row of the nearest part of the mask, take the leftmost and rightmost runway
   pixel; their midpoint lies on the runway centerline (perspective keeps straight lines straight
   and the midpoint of a row segment of a symmetric strip is its centerline point).
2. Fit the centerline x = a*y + b through those midpoints (least squares).
3. At the reference row (the lowest, i.e. nearest, row of the mask) compare the centerline with the
   aircraft axis column of the image:
       centerline_offset_norm = (x_centerline - x_axis) / (W / 2)     -1 .. +1
   negative = runway centerline appears to the left of the aircraft axis.
4. If the real runway width is configured, the pixels-per-metre scale of that row gives a metric
   estimate of the lateral offset:
       lateral_offset_m = (x_axis - x_centerline) * runway_width_m / width_px
   positive = aircraft to the right of the centerline.

Assumptions (stated with every result): the camera looks along the aircraft's longitudinal axis
(the axis column is configurable to account for the pilot-seat view offset) and the wings are
close to level, so one image row lies at one distance on the ground. Under roll the metric estimate
degrades; the normalized offset and the tilt are still reported.
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass
from typing import Any, Dict, Optional

import numpy as np

MIN_ROW_PIXELS = 3
MIN_ROWS_FOR_FIT = 5
DEFAULT_NEAR_FRACTION = 0.6


@dataclass
class RunwayGeometry:
    rows_used: int
    reference_row: int
    centerline_x_px: float
    axis_x_px: float
    width_px: float
    centerline_offset_norm: float
    centerline_tilt_deg: float
    lateral_offset_m: Optional[float]
    image_width: int
    image_height: int

    def as_dict(self) -> Dict[str, Any]:
        return {k: (round(v, 4) if isinstance(v, float) else v) for k, v in asdict(self).items()}


def centerline_from_mask(
    mask: np.ndarray,
    axis_x_norm: float = 0.0,
    runway_width_m: Optional[float] = None,
    near_fraction: float = DEFAULT_NEAR_FRACTION,
) -> Optional[RunwayGeometry]:
    """
    :param mask: H x W array, non-zero = runway.
    :param axis_x_norm: aircraft axis column in -1..+1 (0 = image centre).
    :param runway_width_m: real runway width for the metric estimate (None = not computed).
    :param near_fraction: share of the mask's vertical extent, from its bottom, used for the fit.
    :return: geometry or None when the mask is too small to fit a centerline.
    """
    if mask.ndim != 2:
        raise ValueError(f"mask must be 2-D, got shape {mask.shape}")
    if not -1.0 <= axis_x_norm <= 1.0:
        raise ValueError("axis_x_norm must be within -1..1")
    if runway_width_m is not None and runway_width_m <= 0:
        raise ValueError("runway_width_m must be positive")

    binary = mask > 0
    height, width = binary.shape
    rows_any = np.flatnonzero(binary.any(axis=1))
    if rows_any.size < MIN_ROWS_FOR_FIT:
        return None

    top, bottom = int(rows_any[0]), int(rows_any[-1])
    start = bottom - int(round((bottom - top) * near_fraction))
    ys, mids, widths = [], [], []
    for y in range(max(start, top), bottom + 1):
        cols = np.flatnonzero(binary[y])
        if cols.size < MIN_ROW_PIXELS:
            continue
        left, right = cols[0], cols[-1]
        ys.append(y)
        mids.append((left + right) / 2.0)
        widths.append(float(right - left + 1))
    if len(ys) < MIN_ROWS_FOR_FIT:
        return None

    y_arr = np.asarray(ys, dtype=float)
    x_arr = np.asarray(mids, dtype=float)
    slope, intercept = np.polyfit(y_arr, x_arr, 1)  # x = slope * y + intercept

    ref_row = ys[-1]
    x_center = slope * ref_row + intercept
    width_px = widths[-1]
    axis_x = (width / 2.0) * (1.0 + axis_x_norm)
    offset_norm = (x_center - axis_x) / (width / 2.0)
    # Tilt of the centerline against the image vertical; positive = far end leans to the right.
    tilt_deg = math.degrees(math.atan(-slope))

    lateral_m = None
    if runway_width_m is not None and width_px > 0:
        lateral_m = (axis_x - x_center) * runway_width_m / width_px

    return RunwayGeometry(
        rows_used=len(ys),
        reference_row=int(ref_row),
        centerline_x_px=float(x_center),
        axis_x_px=float(axis_x),
        width_px=float(width_px),
        centerline_offset_norm=float(offset_norm),
        centerline_tilt_deg=float(tilt_deg),
        lateral_offset_m=None if lateral_m is None else float(lateral_m),
        image_width=int(width),
        image_height=int(height),
    )
