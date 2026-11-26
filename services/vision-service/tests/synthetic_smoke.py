#!/usr/bin/env python3
"""
End-to-end smoke test of the vision tooling on SYNTHETIC images (not for any reported result).

Draws simple "runways" (grey trapezoids on a ground/sky background) with exact polygon labels,
then runs the real tools: prepare_dataset.py -> train.py (a few CPU epochs) -> benchmark.py ->
vision_client.py on a folder. It checks that the pipeline works mechanically; accuracy and timing
for the thesis must come from frames captured in X-Plane.

    python services/vision-service/tests/synthetic_smoke.py --work /tmp/vision_smoke
"""

from __future__ import annotations

import argparse
import csv
import json
import random
import subprocess
import sys
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent.parent
W, H = 640, 360


def draw_frame(rng: random.Random):
    import cv2

    img = np.zeros((H, W, 3), dtype=np.uint8)
    horizon = rng.randint(90, 150)
    img[:horizon] = (rng.randint(170, 230), rng.randint(140, 190), rng.randint(90, 130))  # sky (BGR)
    img[horizon:] = (rng.randint(40, 70), rng.randint(90, 130), rng.randint(50, 80))  # ground
    noise = np.random.default_rng(rng.randint(0, 1 << 30)).integers(-12, 12, img.shape)
    img = np.clip(img.astype(int) + noise, 0, 255).astype(np.uint8)

    top_y = horizon + rng.randint(5, 30)
    cx_top = W / 2 + rng.uniform(-60, 60)
    cx_bottom = W / 2 + rng.uniform(-160, 160)
    half_top, half_bottom = rng.uniform(4, 12), rng.uniform(90, 200)
    poly = np.array([
        [cx_top - half_top, top_y], [cx_top + half_top, top_y],
        [cx_bottom + half_bottom, H - 1], [cx_bottom - half_bottom, H - 1],
    ])
    poly[:, 0] = np.clip(poly[:, 0], 0, W - 1)
    cv2.fillPoly(img, [np.round(poly).astype(np.int32)], (rng.randint(80, 110),) * 3)
    label = "0 " + " ".join(f"{x / W:.6f} {y / H:.6f}" for x, y in poly)
    return img, label


def run(cmd):
    print("$", " ".join(str(c) for c in cmd), flush=True)
    subprocess.run([sys.executable, *map(str, cmd)], check=True)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--work", type=Path, default=Path("/tmp/vision_smoke"))
    ap.add_argument("--per-session", type=int, default=60)
    ap.add_argument("--epochs", type=int, default=8)
    args = ap.parse_args()

    import cv2

    rng = random.Random(7)
    raw = args.work / "raw"
    for s in range(4):
        session = raw / f"20260101T00000{s}Z"
        (session / "images").mkdir(parents=True, exist_ok=True)
        (session / "labels").mkdir(parents=True, exist_ok=True)
        for i in range(args.per_session):
            img, label = draw_frame(rng)
            name = f"{session.name}_{i:06d}"
            cv2.imwrite(str(session / "images" / f"{name}.jpg"), img)
            (session / "labels" / f"{name}.txt").write_text(label + "\n", encoding="utf-8")

    dataset = args.work / "dataset"
    run([HERE / "prepare_dataset.py", *sorted(raw.iterdir()), "--out", dataset, "--val", "0.25", "--test", "0.25"])
    run([HERE / "train.py", "--data", dataset / "data.yaml", "--model", "yolo11n-seg.pt", "--epochs", args.epochs,
         "--imgsz", "320", "--batch", "8", "--device", "cpu", "--project", args.work / "runs", "--name", "smoke"])
    best = args.work / "runs" / "smoke" / "weights" / "best.pt"
    metrics = json.loads((best.parent.parent / "metrics.json").read_text(encoding="utf-8"))
    run([HERE / "benchmark.py", "--model", best, "--images", dataset / "images" / "test", "--imgsz", "320",
         "--out", args.work / "benchmark.json"])
    log = args.work / "client_log.csv"
    run([HERE / "vision_client.py", "--model", best, "--source", dataset / "images" / "test", "--imgsz", "320",
         "--no-send", "--log", log, "--runway-width-m", "45"])

    with open(log, newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    detected = sum(r["detected"] == "1" for r in rows)
    bench = json.loads((args.work / "benchmark.json").read_text(encoding="utf-8"))
    print(json.dumps({
        "val_mask_mAP50": metrics["val"]["seg"]["mAP50"],
        "test_mask_mAP50": metrics.get("test", {}).get("seg", {}).get("mAP50"),
        "client_frames": len(rows),
        "client_detected": detected,
        "benchmark_pipeline_ms_mean": bench["pipeline_ms"]["mean"],
    }, indent=2))
    return 0 if rows and detected > 0 else 1


if __name__ == "__main__":
    sys.exit(main())
