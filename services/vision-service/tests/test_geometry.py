"""
Tests for the runway centerline geometry on synthetic masks with known answers.
"""

import math
import os
import sys

import numpy as np
import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from runway_geometry import centerline_from_mask  # noqa: E402

H, W = 720, 1280


def trapezoid(center_bottom, half_bottom, center_top, half_top, y_top=360, y_bottom=H - 1):
    """Runway seen in perspective: wide at the bottom (near), narrow at the top (far)."""
    mask = np.zeros((H, W), dtype=np.uint8)
    for y in range(y_top, y_bottom + 1):
        t = (y - y_top) / (y_bottom - y_top)
        c = center_top + (center_bottom - center_top) * t
        half = half_top + (half_bottom - half_top) * t
        mask[y, int(round(c - half)):int(round(c + half)) + 1] = 1
    return mask


def test_centred_runway_has_no_offset():
    g = centerline_from_mask(trapezoid(W / 2, 300, W / 2, 20))
    assert abs(g.centerline_offset_norm) < 0.01
    assert abs(g.centerline_tilt_deg) < 0.5
    assert g.reference_row == H - 1


def test_runway_left_of_axis_means_aircraft_right_of_centerline():
    # Centerline 128 px left of the image centre at the bottom row; runway 601 px wide there.
    g = centerline_from_mask(trapezoid(W / 2 - 128, 300, W / 2 - 40, 20), runway_width_m=45.0)
    assert g.centerline_offset_norm == pytest.approx(-0.2, abs=0.01)
    expected_m = 128 * 45.0 / 601
    assert g.lateral_offset_m == pytest.approx(expected_m, rel=0.02)
    assert g.lateral_offset_m > 0  # positive = aircraft to the right of the centerline


def test_tilt_sign_far_end_to_the_right():
    g = centerline_from_mask(trapezoid(W / 2, 300, W / 2 + 200, 20))
    assert g.centerline_tilt_deg > 0
    slope = -200 / (H - 1 - 360)  # dx/dy, y downwards
    assert g.centerline_tilt_deg == pytest.approx(math.degrees(math.atan(-slope)), abs=0.5)


def test_axis_calibration_shifts_reference():
    mask = trapezoid(W / 2 - 64, 300, W / 2 - 64, 20)
    assert centerline_from_mask(mask, axis_x_norm=-0.1).centerline_offset_norm == pytest.approx(0.0, abs=0.01)


def test_no_metres_without_runway_width():
    assert centerline_from_mask(trapezoid(W / 2, 300, W / 2, 20)).lateral_offset_m is None


def test_tiny_or_empty_mask_gives_none():
    assert centerline_from_mask(np.zeros((H, W), dtype=np.uint8)) is None
    speck = np.zeros((H, W), dtype=np.uint8)
    speck[700:703, 600:610] = 1
    assert centerline_from_mask(speck) is None


def test_invalid_arguments():
    with pytest.raises(ValueError):
        centerline_from_mask(np.zeros((H, W, 3)))
    with pytest.raises(ValueError):
        centerline_from_mask(trapezoid(W / 2, 300, W / 2, 20), axis_x_norm=2.0)
    with pytest.raises(ValueError):
        centerline_from_mask(trapezoid(W / 2, 300, W / 2, 20), runway_width_m=0)
