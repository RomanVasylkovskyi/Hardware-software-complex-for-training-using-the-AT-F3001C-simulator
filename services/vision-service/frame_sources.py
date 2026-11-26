"""
Frame sources for the vision client and the dataset capture tool.

ScreenSource captures the X-Plane window region of the screen (mss) on the simulator PC.
VideoSource / FolderSource replay recorded material for offline evaluation.
Every frame comes with the Unix time at which it was obtained.
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Iterator, Optional, Sequence, Tuple

import numpy as np

Frame = Tuple[np.ndarray, float]  # BGR image, capture Unix time
IMAGE_SUFFIXES = (".jpg", ".jpeg", ".png", ".bmp")


def parse_region(text: Optional[str]) -> Optional[Tuple[int, int, int, int]]:
    """'left,top,width,height' -> tuple, or None."""
    if not text:
        return None
    parts = [int(p) for p in text.split(",")]
    if len(parts) != 4 or parts[2] <= 0 or parts[3] <= 0:
        raise ValueError(f"Region must be 'left,top,width,height' with positive size, got {text!r}")
    return parts[0], parts[1], parts[2], parts[3]


class ScreenSource:
    def __init__(self, monitor: int = 1, region: Optional[Sequence[int]] = None, fps: float = 10.0) -> None:
        try:
            import mss
        except ImportError as e:
            raise ImportError("mss is not installed: pip install -r requirements.txt") from e
        self._sct = mss.mss()
        if region is not None:
            left, top, width, height = region
            self.area = {"left": left, "top": top, "width": width, "height": height}
        else:
            if monitor < 1 or monitor >= len(self._sct.monitors):
                raise ValueError(f"Monitor {monitor} not found; available 1..{len(self._sct.monitors) - 1}")
            self.area = dict(self._sct.monitors[monitor])
        self.interval = 1.0 / fps if fps > 0 else 0.0

    def frames(self) -> Iterator[Frame]:
        next_at = time.perf_counter()
        while True:
            now = time.perf_counter()
            if now < next_at:
                time.sleep(next_at - now)
            next_at = max(next_at + self.interval, time.perf_counter())
            shot = self._sct.grab(self.area)
            captured = time.time()
            frame = np.asarray(shot, dtype=np.uint8)[:, :, :3]  # BGRA -> BGR
            yield np.ascontiguousarray(frame), captured


class VideoSource:
    def __init__(self, path: str, realtime: bool = False) -> None:
        import cv2

        self._cap = cv2.VideoCapture(path)
        if not self._cap.isOpened():
            raise FileNotFoundError(f"Cannot open video {path}")
        fps = self._cap.get(cv2.CAP_PROP_FPS) or 0.0
        self.interval = 1.0 / fps if (realtime and fps > 0) else 0.0

    def frames(self) -> Iterator[Frame]:
        while True:
            started = time.perf_counter()
            ok, frame = self._cap.read()
            if not ok:
                return
            yield frame, time.time()
            if self.interval:
                time.sleep(max(0.0, self.interval - (time.perf_counter() - started)))


class FolderSource:
    def __init__(self, folder: str) -> None:
        self.paths = sorted(p for p in Path(folder).iterdir() if p.suffix.lower() in IMAGE_SUFFIXES)
        if not self.paths:
            raise FileNotFoundError(f"No images in {folder}")

    def frames(self) -> Iterator[Frame]:
        import cv2

        for path in self.paths:
            frame = cv2.imread(str(path))
            if frame is None:
                raise ValueError(f"Unreadable image {path}")
            yield frame, time.time()


def open_source(spec: str, monitor: int = 1, region: Optional[str] = None, fps: float = 10.0, realtime: bool = False):
    """'screen' | path to a video file | path to a folder of images."""
    if spec == "screen":
        return ScreenSource(monitor=monitor, region=parse_region(region), fps=fps)
    path = Path(spec)
    if path.is_dir():
        return FolderSource(spec)
    if path.is_file():
        return VideoSource(spec, realtime=realtime)
    raise FileNotFoundError(f"Source not found: {spec}")
