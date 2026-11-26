#!/usr/bin/env python3
"""
Vision client: X-Plane cockpit image -> YOLO11 runway segmentation -> centerline geometry ->
gateway (/api/vision/result), which adds it to the stream for every screen and to the journal.

Runs natively on the simulator PC (screen capture is not possible from a Docker container):

    pip install -r services/vision-service/requirements.txt
    python services/vision-service/vision_client.py --model runs/runway/weights/best.pt ^
        --gateway http://127.0.0.1:8000 --token <INSTRUCTOR_TOKEN> --region 0,0,1920,1080

The gateway needs VISION_ENABLED=true. Offline evaluation on a video or an image folder:

    python services/vision-service/vision_client.py --model best.pt --source flight.mp4 --no-send --log out.csv
"""

from __future__ import annotations

import argparse
import csv
import logging
import sys
import time
from pathlib import Path
from typing import Any, Dict, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent))

from detector import RunwaySegmenter  # noqa: E402
from frame_sources import open_source  # noqa: E402
from runway_geometry import centerline_from_mask  # noqa: E402

logger = logging.getLogger("vision-client")

LOG_COLUMNS = [
    "frame_unix", "detected", "confidence", "centerline_offset_norm", "centerline_tilt_deg",
    "lateral_offset_m", "width_px", "inference_ms", "pipeline_ms", "sent", "error",
]


def build_result(detection, geometry, frame_time: float, args, model_name: str) -> Dict[str, Any]:
    return {
        "frame_time": frame_time,
        "detected": bool(detection.detected and geometry is not None),
        "confidence": detection.confidence,
        "bbox_norm": detection.bbox_norm,
        "geometry": None if geometry is None else geometry.as_dict(),
        "inference_ms": round(detection.inference_ms, 3),
        "pipeline_ms": round((time.time() - frame_time) * 1000.0, 3),
        "model": model_name,
        "source": "screen" if args.source == "screen" else Path(args.source).name,
        "axis_x_norm": args.axis_x,
        "runway_width_m": args.runway_width_m,
    }


class GatewaySender:
    def __init__(self, base_url: str, token: str, timeout: float = 0.5) -> None:
        import httpx

        headers = {"X-Instructor-Token": token} if token else {}
        self.client = httpx.Client(base_url=base_url.rstrip("/"), headers=headers, timeout=timeout)
        self.failures = 0

    def send(self, result: Dict[str, Any]) -> Optional[str]:
        """Returns None on success, otherwise the error text (the loop keeps running)."""
        try:
            res = self.client.post("/api/vision/result", json=result)
        except Exception as e:  # network errors of any kind: report and continue
            self.failures += 1
            return f"{type(e).__name__}: {e}"
        if res.status_code != 200:
            self.failures += 1
            return f"HTTP {res.status_code}: {res.text[:200]}"
        return None


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--model", required=True, help="trained YOLO11 segmentation weights (.pt)")
    ap.add_argument("--source", default="screen", help="'screen', a video file or a folder of images")
    ap.add_argument("--monitor", type=int, default=1, help="monitor number for --source screen")
    ap.add_argument("--region", default=None, help="screen region 'left,top,width,height' (X-Plane window)")
    ap.add_argument("--fps", type=float, default=10.0, help="capture rate for --source screen")
    ap.add_argument("--realtime", action="store_true", help="play a video at its own frame rate")
    ap.add_argument("--device", default="cpu", help="'cpu' or CUDA device index, e.g. 0")
    ap.add_argument("--imgsz", type=int, default=640)
    ap.add_argument("--conf", type=float, default=0.25, help="minimum detection confidence")
    ap.add_argument("--axis-x", type=float, default=0.0,
                    help="aircraft axis column in -1..1 (calibrate on the runway centerline on the ground)")
    ap.add_argument("--runway-width-m", type=float, default=None,
                    help="real runway width for the metric offset (from the aerodrome AIP); omit = no metres")
    ap.add_argument("--gateway", default="http://127.0.0.1:8000")
    ap.add_argument("--token", default="", help="INSTRUCTOR_TOKEN of the gateway")
    ap.add_argument("--no-send", action="store_true", help="do not post to the gateway (offline evaluation)")
    ap.add_argument("--log", default=None, help="write every result to this CSV file")
    ap.add_argument("--max-frames", type=int, default=0, help="stop after N frames (0 = run until stopped)")
    args = ap.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)  # one INFO line per frame otherwise

    segmenter = RunwaySegmenter(args.model, device=args.device, imgsz=args.imgsz, conf=args.conf)
    segmenter.warmup()
    source = open_source(args.source, monitor=args.monitor, region=args.region, fps=args.fps, realtime=args.realtime)
    sender = None if args.no_send else GatewaySender(args.gateway, args.token)

    log_file = open(args.log, "w", newline="", encoding="utf-8") if args.log else None
    log_writer = csv.writer(log_file) if log_file else None
    if log_writer:
        log_writer.writerow(LOG_COLUMNS)

    frames = 0
    last_report = time.time()
    errors_since_report = 0
    try:
        for frame, captured in source.frames():
            detection = segmenter.detect(frame)
            geometry = None
            if detection.detected and detection.mask is not None:
                geometry = centerline_from_mask(detection.mask, axis_x_norm=args.axis_x,
                                                runway_width_m=args.runway_width_m)
            result = build_result(detection, geometry, captured, args, segmenter.model_name)

            error = sender.send(result) if sender else None
            if error:
                errors_since_report += 1
                if errors_since_report == 1:
                    logger.warning("Gateway rejected/unreachable: %s", error)

            if log_writer:
                g = result["geometry"] or {}
                log_writer.writerow([
                    f"{captured:.6f}", int(result["detected"]), result["confidence"],
                    g.get("centerline_offset_norm"), g.get("centerline_tilt_deg"), g.get("lateral_offset_m"),
                    g.get("width_px"), result["inference_ms"], result["pipeline_ms"],
                    "" if sender is None else int(error is None), error or "",
                ])

            frames += 1
            if time.time() - last_report >= 10.0:
                logger.info("%d frames processed, last: detected=%s inference %.1f ms, pipeline %.1f ms, %d send errors in 10 s",
                            frames, result["detected"], result["inference_ms"], result["pipeline_ms"], errors_since_report)
                last_report, errors_since_report = time.time(), 0
            if args.max_frames and frames >= args.max_frames:
                break
    except KeyboardInterrupt:
        logger.info("Stopped by user")
    finally:
        if log_file:
            log_file.close()
    logger.info("Done: %d frames", frames)
    return 0


if __name__ == "__main__":
    sys.exit(main())
