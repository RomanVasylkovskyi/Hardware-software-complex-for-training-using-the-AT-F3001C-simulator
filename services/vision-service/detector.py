"""
YOLO11 runway segmentation wrapper (Ultralytics).

The model is trained with tools in this folder (train.py) on frames captured from X-Plane
(capture_dataset.py). Until a trained model exists the service cannot run: there is no fallback
detector, so nothing is ever reported that a model did not actually detect.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional

import numpy as np

RUNWAY_CLASS_NAME = "runway"


@dataclass
class Detection:
    detected: bool
    confidence: Optional[float]
    bbox_norm: Optional[List[float]]  # x1, y1, x2, y2 in 0..1
    mask: Optional[np.ndarray]  # H x W bool at the input frame resolution
    inference_ms: float  # model forward pass as reported by Ultralytics
    total_ms: float  # pre-processing + inference + post-processing + mask rasterisation


class RunwaySegmenter:
    def __init__(self, model_path: str, device: str = "cpu", imgsz: int = 640, conf: float = 0.25) -> None:
        path = Path(model_path)
        if not path.is_file():
            raise FileNotFoundError(f"Model weights not found: {path}. Train one with train.py first.")
        try:
            from ultralytics import YOLO  # imported lazily: heavy, and not needed by the geometry tests
        except ImportError as e:
            raise ImportError("ultralytics is not installed: pip install -r requirements.txt") from e
        try:
            import cv2  # noqa: F401  (needed to rasterise polygons)
        except ImportError as e:
            raise ImportError("opencv-python is not installed: pip install -r requirements.txt") from e

        self.model = YOLO(str(path))
        if getattr(self.model, "task", None) != "segment":
            raise ValueError(f"{path.name} is a '{self.model.task}' model; a segmentation model (-seg) is required")
        names = self.model.names
        matches = [cid for cid, name in names.items() if name == RUNWAY_CLASS_NAME]
        if not matches:
            raise ValueError(f"Model classes {names} have no '{RUNWAY_CLASS_NAME}' class")
        self.runway_class = matches[0]
        self.model_name = path.name
        self.device = device
        self.imgsz = imgsz
        self.conf = conf

    def warmup(self, shape=(720, 1280, 3), runs: int = 3) -> None:
        dummy = np.zeros(shape, dtype=np.uint8)
        for _ in range(runs):
            self.model.predict(dummy, imgsz=self.imgsz, conf=self.conf, device=self.device, verbose=False)

    def detect(self, frame_bgr: np.ndarray) -> Detection:
        import cv2

        started = time.perf_counter()
        result = self.model.predict(
            frame_bgr, imgsz=self.imgsz, conf=self.conf, device=self.device,
            classes=[self.runway_class], verbose=False,
        )[0]
        inference_ms = float(result.speed.get("inference", 0.0))

        boxes = result.boxes
        if boxes is None or len(boxes) == 0 or result.masks is None:
            return Detection(False, None, None, None, inference_ms, (time.perf_counter() - started) * 1000.0)

        best = int(boxes.conf.argmax())
        confidence = float(boxes.conf[best])
        h, w = frame_bgr.shape[:2]
        x1, y1, x2, y2 = (float(v) for v in boxes.xyxy[best].tolist())
        polygon = result.masks.xy[best]  # pixel coordinates at the input resolution
        mask = np.zeros((h, w), dtype=np.uint8)
        if len(polygon) >= 3:
            cv2.fillPoly(mask, [np.round(polygon).astype(np.int32)], 1)
        total_ms = (time.perf_counter() - started) * 1000.0
        return Detection(
            detected=bool(mask.any()),
            confidence=confidence,
            bbox_norm=[x1 / w, y1 / h, x2 / w, y2 / h],
            mask=mask.astype(bool),
            inference_ms=inference_ms,
            total_ms=total_ms,
        )
