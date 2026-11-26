#!/usr/bin/env python3
"""
Capture cockpit frames from X-Plane for the runway segmentation dataset.

Run on the simulator PC while flying circuits (Default C172SP G1000, UKLL RWY 13):

    python services/vision-service/capture_dataset.py --out datasets/raw --region 0,0,1920,1080 ^
        --every 0.5 --max-agl 1500 --gateway http://127.0.0.1:8000

Every saved frame gets a row in <out>/<session>/frames.csv with the flight state taken from the
gateway at the same moment (height, speeds, attitude, position, flight phase), so the dataset can
be filtered and split by flight condition and the CV offset compared with the GPS track later.
Without the gateway (--no-telemetry) only the images and capture times are saved.

Label the images in CVAT or Label Studio with one polygon class "runway" and export them in
YOLO segmentation format, then run prepare_dataset.py.
"""

from __future__ import annotations

import argparse
import csv
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent))

from frame_sources import open_source  # noqa: E402

FRAME_COLUMNS = [
    "image", "capture_unix", "telemetry_age_ms", "altitude_agl_ft", "altitude_msl_ft", "indicated_airspeed_kt",
    "vertical_speed_fpm", "pitch_deg", "roll_deg", "heading_true_deg", "latitude", "longitude", "flight_phase",
]


def fetch_state(client, gateway: str) -> Optional[Dict[str, Any]]:
    try:
        res = client.get(f"{gateway.rstrip('/')}/api/telemetry")
        res.raise_for_status()
        return res.json()
    except Exception as e:  # report and keep capturing images
        print(f"[capture] telemetry unavailable: {e}", file=sys.stderr)
        return None


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", default="datasets/raw", help="output folder")
    ap.add_argument("--source", default="screen", help="'screen', a video file or an image folder")
    ap.add_argument("--monitor", type=int, default=1)
    ap.add_argument("--region", default=None, help="'left,top,width,height' of the X-Plane window")
    ap.add_argument("--every", type=float, default=0.5, help="seconds between saved frames")
    ap.add_argument("--gateway", default="http://127.0.0.1:8000")
    ap.add_argument("--no-telemetry", action="store_true", help="do not query the gateway")
    ap.add_argument("--min-agl", type=float, default=None, help="save only at or above this height, ft")
    ap.add_argument("--max-agl", type=float, default=None, help="save only at or below this height, ft")
    ap.add_argument("--max-frames", type=int, default=0)
    ap.add_argument("--quality", type=int, default=92, help="JPEG quality")
    args = ap.parse_args()

    import cv2

    session = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out_dir = Path(args.out) / session
    (out_dir / "images").mkdir(parents=True, exist_ok=True)
    client = None
    if not args.no_telemetry:
        import httpx
        client = httpx.Client(timeout=0.5)

    fps = 1.0 / args.every if args.every > 0 else 0.0
    source = open_source(args.source, monitor=args.monitor, region=args.region, fps=fps)
    saved = skipped = 0
    with open(out_dir / "frames.csv", "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(FRAME_COLUMNS)
        try:
            for frame, captured in source.frames():
                payload = fetch_state(client, args.gateway) if client else None
                tel = (payload or {}).get("telemetry") or {}
                analytics = (payload or {}).get("analytics") or {}
                agl = tel.get("altitude_agl_ft")
                if args.min_agl is not None and (agl is None or agl < args.min_agl):
                    skipped += 1
                    continue
                if args.max_agl is not None and (agl is None or agl > args.max_agl):
                    skipped += 1
                    continue
                name = f"{session}_{saved:06d}.jpg"
                if not cv2.imwrite(str(out_dir / "images" / name), frame, [cv2.IMWRITE_JPEG_QUALITY, args.quality]):
                    raise OSError(f"Cannot write {name}")
                source_time = (payload or {}).get("source_time")
                writer.writerow([
                    name, f"{captured:.6f}",
                    "" if source_time is None else round((captured - source_time) * 1000.0, 1),
                    agl, tel.get("altitude_msl_ft"), tel.get("indicated_airspeed_kt"), tel.get("vertical_speed_fpm"),
                    tel.get("pitch_deg"), tel.get("roll_deg"), tel.get("heading_true_deg"),
                    tel.get("latitude"), tel.get("longitude"),
                    (analytics.get("flight_phase") or {}).get("phase", ""),
                ])
                saved += 1
                if saved % 50 == 0:
                    f.flush()
                    print(f"[capture] {saved} frames saved ({skipped} skipped by height filter)")
                if args.max_frames and saved >= args.max_frames:
                    break
        except KeyboardInterrupt:
            pass
    print(f"[capture] {saved} frames in {out_dir} ({skipped} skipped)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
