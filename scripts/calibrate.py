#!/usr/bin/env python3
"""Fit a 2D similarity transform from reviewed control points; never edit images."""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path


def point(value):
    if not isinstance(value, list) or len(value) != 2:
        raise ValueError("point must be [x, y]")
    if any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) for v in value):
        raise ValueError("coordinates must be finite numbers")
    return tuple(float(v) for v in value)


def positive(value, name):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
        raise ValueError(f"{name} must be positive and finite")
    return float(value)


def calibrate(data):
    if not isinstance(data, dict):
        raise ValueError("controls JSON root must be an object")
    if data.get("schema_version") != 1 or not isinstance(data.get("unit"), str) or not data["unit"].strip():
        raise ValueError("schema_version=1 and a target unit are required")
    limit = positive(data["max_residual"], "max_residual")
    down = data.get("source_y_down", False)
    if not isinstance(down, bool):
        raise ValueError("source_y_down must be boolean")
    fit, check = data.get("fit", []), data.get("check", [])
    if not isinstance(fit, list) or not isinstance(check, list):
        raise ValueError("fit and check must be arrays")
    if len(fit) < 2 or len(check) < 1:
        raise ValueError("at least 2 fit points and 1 independent check point required")
    identifiers, source_points, rows = set(), set(), []
    for kind, entries in (("fit", fit), ("check", check)):
        for row in entries:
            if not isinstance(row, dict):
                raise ValueError("each control point must be an object")
            ident = row.get("id")
            if not isinstance(ident, str) or not ident or ident in identifiers:
                raise ValueError("point ids must be nonempty and unique")
            identifiers.add(ident)
            src, dst = point(row["source"]), point(row["target"])
            if src in source_points:
                raise ValueError("source points must be distinct, including independent check points")
            source_points.add(src)
            rows.append((kind, ident, (src[0], -src[1] if down else src[1]), dst))
    fits = [r for r in rows if r[0] == "fit"]
    sx = sum(r[2][0] for r in fits) / len(fits)
    sy = sum(r[2][1] for r in fits) / len(fits)
    tx = sum(r[3][0] for r in fits) / len(fits)
    ty = sum(r[3][1] for r in fits) / len(fits)
    denom = sum((r[2][0] - sx) ** 2 + (r[2][1] - sy) ** 2 for r in fits)
    if denom <= 1e-24:
        raise ValueError("degenerate fit controls")
    a = sum((r[2][0] - sx) * (r[3][0] - tx) + (r[2][1] - sy) * (r[3][1] - ty) for r in fits) / denom
    b = sum((r[2][0] - sx) * (r[3][1] - ty) - (r[2][1] - sy) * (r[3][0] - tx) for r in fits) / denom
    scale = positive(math.hypot(a, b), "fitted scale")
    dx, dy = tx - a * sx + b * sy, ty - b * sx - a * sy
    residuals = []
    for kind, ident, (x, y), (u, v) in rows:
        actual = (a * x - b * y + dx, b * x + a * y + dy)
        err = math.hypot(actual[0] - u, actual[1] - v)
        if not all(math.isfinite(n) for n in (*actual, err)):
            raise ValueError("nonfinite transform result")
        residuals.append({"kind": kind, "id": ident, "predicted": actual, "target": [u, v], "residual": err})
    # Collinear controls cannot test transverse distortion even with a withheld point.
    coords = [r[2] for r in rows]
    origin = coords[0]
    far = max(coords[1:], key=lambda p: math.dist(p, origin))
    span = math.dist(far, origin)
    transverse = max(abs((far[0]-origin[0])*(p[1]-origin[1]) - (far[1]-origin[1])*(p[0]-origin[0])) / span for p in coords)
    two_directions = transverse > span * 1e-6
    maximum = max(r["residual"] for r in residuals)
    return {
        "schema_version": 1, "unit": data["unit"], "source_y_down": down,
        "formula": "First negate source y if source_y_down; X=a*x-b*y+dx, Y=b*x+a*y+dy",
        "transform": {"a": a, "b": b, "dx": dx, "dy": dy, "scale": scale, "rotation_deg": math.degrees(math.atan2(b, a))},
        "residuals": residuals, "rms": math.sqrt(sum(r["residual"]**2 for r in residuals) / len(rows)),
        "max_residual": maximum, "allowed_residual": limit, "two_direction_controls": two_directions,
        "status": "within_requested_residual" if maximum <= limit and two_directions else "review_required",
        "limit": "Control-point fit only; does not establish scan fidelity, whole-sheet accuracy or source dimension truth.",
    }


def write_json_new(path, data):
    serialized = json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    with Path(path).open("x", encoding="utf-8", newline="\n") as stream:
        stream.write(serialized)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("controls", type=Path)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    try:
        result = calibrate(json.loads(args.controls.read_text(encoding="utf-8-sig")))
        if args.out:
            write_json_new(args.out, result)
        print(json.dumps(result, ensure_ascii=False, allow_nan=False))
        return 0 if result["status"] == "within_requested_residual" else 1
    except (ValueError, KeyError, TypeError, OSError) as error:
        print(json.dumps({"error": str(error)}, ensure_ascii=False))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
