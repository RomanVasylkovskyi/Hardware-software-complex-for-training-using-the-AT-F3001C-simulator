#!/usr/bin/env python3
"""
Per-frame processing time of the whole vision pipeline on this PC (for the ТЗ limit 25-30 ms).

    python services/vision-service/benchmark.py --model runs/runway/train/weights/best.pt ^
        --images datasets/runway/images/test --device 0 --out benchmark.json

For every image: model forward pass (Ultralytics "inference"), full detect() (pre/post-processing
and mask rasterisation) and the centerline geometry. Reports mean, p50, p95, max over all images
after warm-up, plus the detection rate.
"""

from __future__ import annotations

import argparse
import json
import math
import platform
import statistics
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from detector import RunwaySegmenter  # noqa: E402
from frame_sources import FolderSource  # noqa: E402
from runway_geometry import centerline_from_mask  # noqa: E402


def stats(values):
    ordered = sorted(values)
    if not ordered:
        return None

    def pct(p):
        pos = (len(ordered) - 1) * p
        lo = math.floor(pos)
        hi = min(lo + 1, len(ordered) - 1)
        return ordered[lo] + (ordered[hi] - ordered[lo]) * (pos - lo)

    return {"n": len(ordered), "mean": statistics.fmean(ordered), "p50": pct(0.5), "p95": pct(0.95), "max": ordered[-1]}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--model", required=True)
    ap.add_argument("--images", required=True, help="folder of frames")
    ap.add_argument("--device", default="cpu")
    ap.add_argument("--imgsz", type=int, default=640)
    ap.add_argument("--conf", type=float, default=0.25)
    ap.add_argument("--warmup", type=int, default=5)
    ap.add_argument("--out", default=None, help="write the report to this JSON file")
    args = ap.parse_args()

    segmenter = RunwaySegmenter(args.model, device=args.device, imgsz=args.imgsz, conf=args.conf)
    frames = [f for f, _ in FolderSource(args.images).frames()]
    segmenter.warmup(shape=frames[0].shape, runs=args.warmup)

    inference, detect, geometry_ms, total = [], [], [], []
    detected = 0
    for frame in frames:
        started = time.perf_counter()
        det = segmenter.detect(frame)
        g_started = time.perf_counter()
        geom = centerline_from_mask(det.mask) if det.detected and det.mask is not None else None
        done = time.perf_counter()
        inference.append(det.inference_ms)
        detect.append(det.total_ms)
        geometry_ms.append((done - g_started) * 1000.0)
        total.append((done - started) * 1000.0)
        detected += int(geom is not None)

    report = {
        "model": segmenter.model_name,
        "device": args.device,
        "imgsz": args.imgsz,
        "images": len(frames),
        "frame_shape": list(frames[0].shape),
        "platform": platform.platform(),
        "processor": platform.processor(),
        "detection_rate": detected / len(frames),
        "inference_ms": stats(inference),
        "detect_total_ms": stats(detect),
        "geometry_ms": stats(geometry_ms),
        "pipeline_ms": stats(total),
    }
    text = json.dumps(report, indent=2, ensure_ascii=False)
    print(text)
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
