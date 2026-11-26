#!/usr/bin/env python3
"""
Train the YOLO11 runway segmentation model and save the metrics for the report.

    python services/vision-service/train.py --data datasets/runway/data.yaml --model yolo11n-seg.pt ^
        --epochs 100 --imgsz 640 --device 0

The starting weights (yolo11n-seg.pt, yolo11s-seg.pt, ...) are pretrained on COCO and are
downloaded by Ultralytics on first use. Results go to runs/runway/<name>/: weights/best.pt is the
model for vision_client.py; metrics.json holds validation (and test, if present) metrics.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


def metrics_dict(metrics) -> dict:
    """Box and mask metrics of an Ultralytics SegmentMetrics object."""
    out = {}
    for kind in ("box", "seg"):
        part = getattr(metrics, kind, None)
        if part is None:
            continue
        out[kind] = {
            "precision": float(part.mp),
            "recall": float(part.mr),
            "mAP50": float(part.map50),
            "mAP50_95": float(part.map),
        }
    out["speed_ms_per_image"] = {k: float(v) for k, v in (getattr(metrics, "speed", {}) or {}).items()}
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data", required=True, help="data.yaml from prepare_dataset.py")
    ap.add_argument("--model", default="yolo11n-seg.pt", help="starting weights (segmentation variant)")
    ap.add_argument("--epochs", type=int, default=100)
    ap.add_argument("--imgsz", type=int, default=640)
    ap.add_argument("--batch", type=int, default=16)
    ap.add_argument("--device", default="0", help="'0' for the first CUDA GPU, 'cpu' otherwise")
    ap.add_argument("--project", default="runs/runway")
    ap.add_argument("--name", default="train")
    ap.add_argument("--patience", type=int, default=30, help="early stopping patience, epochs")
    ap.add_argument("--seed", type=int, default=13)
    args = ap.parse_args()

    if "-seg" not in Path(args.model).stem:
        print("A segmentation model is required (e.g. yolo11n-seg.pt): the geometry needs the runway mask.",
              file=sys.stderr)
        return 1

    from ultralytics import YOLO

    model = YOLO(args.model)
    model.train(
        data=args.data, epochs=args.epochs, imgsz=args.imgsz, batch=args.batch, device=args.device,
        project=args.project, name=args.name, patience=args.patience, seed=args.seed, deterministic=True,
        exist_ok=False,
    )
    run_dir = Path(model.trainer.save_dir)
    best = run_dir / "weights" / "best.pt"
    trained = YOLO(str(best))

    report = {
        "starting_weights": args.model,
        "data": str(Path(args.data).resolve()),
        "epochs_requested": args.epochs,
        "imgsz": args.imgsz,
        "device": args.device,
        "best_weights": str(best),
        "val": metrics_dict(trained.val(data=args.data, split="val", imgsz=args.imgsz, device=args.device)),
    }
    data_yaml = Path(args.data).read_text(encoding="utf-8")
    if "\ntest:" in data_yaml:
        report["test"] = metrics_dict(trained.val(data=args.data, split="test", imgsz=args.imgsz, device=args.device))
    (run_dir / "metrics.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report, indent=2))
    print(f"Model for vision_client.py: {best}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
