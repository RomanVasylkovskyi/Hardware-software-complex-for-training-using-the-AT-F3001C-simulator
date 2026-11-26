#!/usr/bin/env python3
"""
Build a YOLO segmentation dataset from labelled capture sessions.

Input: one or more folders, each with images/ (from capture_dataset.py) and labels/ (YOLO
segmentation .txt exported from CVAT / Label Studio: "class x1 y1 x2 y2 ..." normalised 0..1).
A frame without a label file is a negative example only if --keep-unlabelled is given; otherwise
it is skipped (an unlabelled frame is not the same as a frame without a runway).

Split is done by capture session, not by frame: neighbouring frames of one flight are nearly
identical, and putting them in both train and val would overstate the accuracy.

    python services/vision-service/prepare_dataset.py datasets/raw/2026* --out datasets/runway --val 0.2 --test 0.1
"""

from __future__ import annotations

import argparse
import random
import shutil
import sys
from pathlib import Path
from typing import Dict, List, Tuple

IMAGE_SUFFIXES = (".jpg", ".jpeg", ".png")
CLASS_NAMES = ["runway"]


def validate_label(path: Path) -> List[str]:
    """Returns problems found in a YOLO segmentation label file (empty list = valid)."""
    problems = []
    for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        parts = line.split()
        if not parts:
            continue
        try:
            cls = int(parts[0])
            coords = [float(v) for v in parts[1:]]
        except ValueError:
            problems.append(f"{path.name}:{n}: not numeric")
            continue
        if cls < 0 or cls >= len(CLASS_NAMES):
            problems.append(f"{path.name}:{n}: class {cls} not in {CLASS_NAMES}")
        if len(coords) < 6 or len(coords) % 2:
            problems.append(f"{path.name}:{n}: a polygon needs at least 3 x,y pairs (box labels are not segmentation)")
        if any(c < 0.0 or c > 1.0 for c in coords):
            problems.append(f"{path.name}:{n}: coordinates must be normalised to 0..1")
    return problems


def collect(session: Path, keep_unlabelled: bool) -> Tuple[List[Tuple[Path, Path]], List[str], int]:
    images_dir, labels_dir = session / "images", session / "labels"
    if not images_dir.is_dir():
        raise FileNotFoundError(f"{session} has no images/ folder")
    pairs, problems, unlabelled = [], [], 0
    for image in sorted(p for p in images_dir.iterdir() if p.suffix.lower() in IMAGE_SUFFIXES):
        label = labels_dir / f"{image.stem}.txt"
        if not label.is_file():
            unlabelled += 1
            if keep_unlabelled:
                pairs.append((image, label))
            continue
        found = validate_label(label)
        if found:
            problems.extend(found)
            continue
        pairs.append((image, label))
    return pairs, problems, unlabelled


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("sessions", nargs="+", type=Path)
    ap.add_argument("--out", type=Path, default=Path("datasets/runway"))
    ap.add_argument("--val", type=float, default=0.2, help="share of sessions for validation")
    ap.add_argument("--test", type=float, default=0.1, help="share of sessions for the final test")
    ap.add_argument("--seed", type=int, default=13)
    ap.add_argument("--keep-unlabelled", action="store_true", help="use frames without labels as negatives")
    args = ap.parse_args()

    sessions = sorted(s for s in args.sessions if s.is_dir())
    if len(sessions) < 3:
        print("Need at least 3 capture sessions to split train/val/test by session.", file=sys.stderr)
        return 1

    data: Dict[Path, List[Tuple[Path, Path]]] = {}
    all_problems: List[str] = []
    for session in sessions:
        pairs, problems, unlabelled = collect(session, args.keep_unlabelled)
        data[session] = pairs
        all_problems.extend(problems)
        print(f"{session.name}: {len(pairs)} frames used, {unlabelled} unlabelled, {len(problems)} label problems")
    if all_problems:
        print("Label problems (these frames were skipped):", file=sys.stderr)
        for p in all_problems[:50]:
            print("  " + p, file=sys.stderr)

    order = list(sessions)
    random.Random(args.seed).shuffle(order)
    n_test = max(1, round(len(order) * args.test)) if args.test > 0 else 0
    n_val = max(1, round(len(order) * args.val))
    split = {"test": order[:n_test], "val": order[n_test:n_test + n_val], "train": order[n_test + n_val:]}
    if not split["train"]:
        print("Not enough sessions left for training.", file=sys.stderr)
        return 1

    if args.out.exists():
        shutil.rmtree(args.out)
    counts = {}
    for part, part_sessions in split.items():
        img_dir, lbl_dir = args.out / "images" / part, args.out / "labels" / part
        img_dir.mkdir(parents=True)
        lbl_dir.mkdir(parents=True)
        n = 0
        for session in part_sessions:
            for image, label in data[session]:
                shutil.copy2(image, img_dir / image.name)
                target = lbl_dir / f"{image.stem}.txt"
                if label.is_file():
                    shutil.copy2(label, target)
                else:
                    target.write_text("", encoding="utf-8")  # explicit negative
                n += 1
        counts[part] = (n, [s.name for s in part_sessions])

    yaml_lines = [f"path: {args.out.resolve().as_posix()}", "train: images/train", "val: images/val"]
    if split["test"]:
        yaml_lines.append("test: images/test")
    yaml_lines.append("names:")
    yaml_lines += [f"  {i}: {name}" for i, name in enumerate(CLASS_NAMES)]
    (args.out / "data.yaml").write_text("\n".join(yaml_lines) + "\n", encoding="utf-8")

    for part, (n, names) in counts.items():
        print(f"{part}: {n} frames from {len(names)} session(s): {', '.join(names)}")
    print(f"Dataset: {args.out / 'data.yaml'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
