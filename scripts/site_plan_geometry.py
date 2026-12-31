#!/usr/bin/env python3
"""Build editable site-plan geometry from reviewed source coordinates.

This tool consumes explicit geometry. It does not recognize images, infer hidden
edges, verify calibration, or create dimensions.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import tempfile


APPID = "TY_SITE_PLAN"
TURN_EPS = 1e-7


def finite_number(value, name):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"{name} must be a finite number")
    return float(value)


def source_point(value, name="point"):
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        raise ValueError(f"{name} must contain two coordinates")
    return tuple(finite_number(v, f"{name} coordinate") for v in value)


def positive_number(value, name):
    result = finite_number(value, name)
    if result <= 0:
        raise ValueError(f"{name} must be positive")
    return result


@dataclass(frozen=True)
class SimilarityTransform:
    """The same convention used by calibrate.py, including source-y reflection."""

    a: float
    b: float
    dx: float
    dy: float
    source_y_down: bool

    @classmethod
    def from_data(cls, data):
        if not isinstance(data, dict):
            raise ValueError("transform data must be an object")
        down = data.get("source_y_down")
        if not isinstance(down, bool):
            raise ValueError("source_y_down must be boolean")
        values = data.get("transform")
        if not isinstance(values, dict):
            raise ValueError("transform must be an object")
        result = cls(*(finite_number(values[k], f"transform.{k}") for k in ("a", "b", "dx", "dy")), down)
        if not math.isfinite(result.scale) or result.scale == 0:
            raise ValueError("transform must have a finite, nonzero scale")
        return result

    @property
    def scale(self):
        return math.hypot(self.a, self.b)

    def forward(self, point):
        x, y = source_point(point)
        if self.source_y_down:
            y = -y
        result = (self.a*x - self.b*y + self.dx, self.b*x + self.a*y + self.dy)
        if not all(math.isfinite(v) for v in result):
            raise ValueError("transform produced nonfinite coordinates")
        return result

    def inverse(self, point):
        x, y = source_point(point)
        u, v = x - self.dx, y - self.dy
        scale = self.scale
        a, b = self.a/scale, self.b/scale
        result = ((a*u + b*v)/scale, (-b*u + a*v)/scale)
        if self.source_y_down:
            result = (result[0], -result[1])
        if not all(math.isfinite(n) for n in result):
            raise ValueError("inverse transform produced nonfinite coordinates")
        return result

    def as_dict(self):
        return {"a": self.a, "b": self.b, "dx": self.dx, "dy": self.dy, "scale": self.scale}


def vector(a, b):
    return b[0]-a[0], b[1]-a[1]


def interpolate(point, direction, distance):
    result = (point[0]+direction[0]*distance, point[1]+direction[1]*distance)
    if not all(math.isfinite(v) for v in result):
        raise ValueError("fillet produced nonfinite coordinates")
    return result


def normalize_points(points, closed):
    if not isinstance(points, list):
        raise ValueError("path points must be an array")
    result = []
    for value in points:
        if not isinstance(value, list) or len(value) not in (2, 3):
            raise ValueError("each path point must be [x,y] or [x,y,radius]")
        xy = source_point(value[:2])
        radius = finite_number(value[2], "fillet radius") if len(value) == 3 else 0.
        if radius < 0:
            raise ValueError("fillet radius must be nonnegative")
        result.append([*xy, radius])
    if len(result) >= 2 and result[0][:2] == result[-1][:2]:
        if not closed:
            raise ValueError("open path repeats its first endpoint; set closed explicitly or retain a gap")
        first_explicit = len(points[0]) == 3
        last_explicit = len(points[-1]) == 3
        if first_explicit and last_explicit and result[0][2] != result[-1][2]:
            raise ValueError("repeated closure point has conflicting radii")
        if last_explicit and not first_explicit:
            result[0][2] = result[-1][2]
        result.pop()
    if len(result) < (3 if closed else 2):
        raise ValueError("closed paths require 3 points and open paths require 2 points")
    if not closed and (result[0][2] or result[-1][2]):
        raise ValueError("an open endpoint cannot have a fillet radius")
    pairs = list(zip(result, result[1:]))
    if closed:
        pairs.append((result[-1], result[0]))
    if any(a[:2] == b[:2] for a, b in pairs):
        raise ValueError("adjacent duplicate source points are not allowed")
    return result


def fillet_vertices(points, closed, transform):
    """Return source-normalized points and DXF x,y,bulge vertices.

    A radius belongs to a virtual tangent intersection, in source units.
    Adjacent fillets are checked together before vertices are emitted.
    """
    points = normalize_points(points, closed)
    count = len(points)
    lengths = []
    for i in range(count if closed else count-1):
        length = math.dist(points[i][:2], points[(i+1) % count][:2])
        if not math.isfinite(length) or length == 0:
            raise ValueError("path has a zero or nonfinite edge length")
        lengths.append(length)
    corners = {}
    setbacks = [0.]*count
    for i, p in enumerate(points):
        radius = p[2]
        if not radius:
            continue
        previous, following = points[i-1], points[(i+1) % count]
        u = vector(previous, p)
        v = vector(p, following)
        incoming, outgoing = math.hypot(*u), math.hypot(*v)
        u = (u[0]/incoming, u[1]/incoming)
        v = (v[0]/outgoing, v[1]/outgoing)
        theta = math.atan2(u[0]*v[1]-u[1]*v[0], u[0]*v[0]+u[1]*v[1])
        if abs(theta) < TURN_EPS or math.pi-abs(theta) < TURN_EPS:
            raise ValueError("fillet requires a nondegenerate turn away from 0 and 180 degrees")
        setback = radius*math.tan(abs(theta)/2)
        if not math.isfinite(setback):
            raise ValueError("fillet setback is nonfinite")
        setbacks[i] = setback
        bulge = math.tan(theta/4)*(-1 if transform.source_y_down else 1)
        enter, leave = interpolate(p, u, -setback), interpolate(p, v, setback)
        if enter == leave:
            raise ValueError("fillet is smaller than source coordinate resolution")
        corners[i] = (enter, leave, bulge)
    for i, length in enumerate(lengths):
        needed = setbacks[i] + setbacks[(i+1) % count]
        tolerance = max(length, needed)*1e-12
        if needed > length+tolerance:
            raise ValueError(f"fillets exceed edge {i} length, including neighboring corner setbacks")
        # Canonicalize only proven common tangent points. A tolerance based on
        # absolute source coordinates could erase valid short edges far away
        # from the origin.
        following = (i+1) % count
        if i in corners and following in corners and abs(needed-length) <= tolerance:
            incoming, shared, bulge = corners[i]
            _, outgoing, next_bulge = corners[following]
            corners[i] = (incoming, shared, bulge)
            corners[following] = (shared, outgoing, next_bulge)
    source_vertices = []

    def append(point, bulge):
        if source_vertices:
            previous = source_vertices[-1]
            if previous[:2] == tuple(point):
                if previous[2] and bulge:
                    raise ValueError("two arc starts collapse to one vertex")
                source_vertices[-1] = (*point, previous[2] or bulge)
                return
        source_vertices.append((*point, bulge))

    for i, p in enumerate(points):
        if i in corners:
            enter, leave, bulge = corners[i]
            append(enter, bulge)
            append(leave, 0.)
        else:
            append(p[:2], 0.)
    if closed and len(source_vertices) > 1:
        first, last = source_vertices[0], source_vertices[-1]
        if first[:2] == last[:2]:
            if last[2]:
                raise ValueError("collapsed closure has an outgoing arc")
            source_vertices.pop()
    vertices = [(*transform.forward(p[:2]), p[2]) for p in source_vertices]
    model_pairs = list(zip(vertices, vertices[1:]))
    if closed:
        model_pairs.append((vertices[-1], vertices[0]))
    if any(a[:2] == b[:2] for a, b in model_pairs):
        raise ValueError("transform collapses an edge below model coordinate resolution")
    return points, vertices


def _rows(data, name):
    result = data.get(name, [])
    if not isinstance(result, list):
        raise ValueError(f"{name} must be an array")
    return result


def _source_crop(row):
    if "source_crop" not in row:
        return {}
    crop = row["source_crop"]
    if not isinstance(crop, list) or len(crop) != 4:
        raise ValueError("source_crop must be [left,top,right,bottom]")
    crop = [finite_number(v, "source_crop coordinate") for v in crop]
    if crop[2] <= crop[0] or crop[3] <= crop[1]:
        raise ValueError("source_crop must have positive width and height")
    return {"source_crop": crop}


def build_document(data):
    """Build an in-memory DXF and provenance index, without writing files."""
    import ezdxf

    if not isinstance(data, dict) or type(data.get("schema_version")) is not int or data["schema_version"] != 1:
        raise ValueError("geometry must have schema_version=1")
    if data.get("unit") != "mm":
        raise ValueError("geometry unit must be mm")
    declared_calibration = data.get("calibration_status")
    if declared_calibration not in ("unverified", "checked"):
        raise ValueError("calibration_status must be unverified or checked")
    transform = SimilarityTransform.from_data(data)
    doc = ezdxf.new("R2018")
    doc.units = 4
    doc.header["$INSUNITS"] = 4
    doc.header["$MEASUREMENT"] = 1
    doc.appids.add(APPID)
    model = doc.modelspace()
    identifiers = set()
    records = []
    text_font = data.get("text_font", "simhei.ttf")
    if not isinstance(text_font, str) or not text_font.strip() or "\n" in text_font or "\r" in text_font:
        raise ValueError("text_font must be a nonempty font name")
    doc.styles.new("TY_SITE_TEXT", dxfattribs={"font": text_font})

    def common(row):
        if not isinstance(row, dict):
            raise ValueError("geometry rows must be objects")
        ident, layer = row.get("id"), row.get("layer")
        if (not isinstance(ident, str) or not ident.strip() or ident in identifiers
                or len(ident.encode("utf-8")) > 200 or any(ord(c) < 32 for c in ident)):
            raise ValueError("geometry ids must be nonempty, unique and at most 200 UTF-8 bytes")
        if (not isinstance(layer, str) or not layer.strip() or len(layer) > 255
                or any(c in '<>/\\":;?*|=' or ord(c) < 32 for c in layer)):
            raise ValueError("layer is not a valid DXF layer name")
        identifiers.add(ident)
        if layer not in doc.layers:
            doc.layers.add(layer)
        return {"source_id": ident, "layer": layer, **_source_crop(row)}

    def register(entity, record):
        entity.set_xdata(APPID, [(1000, record["source_id"])])
        record.update(handle=entity.dxf.handle, type=entity.dxftype())
        records.append(record)

    for row in _rows(data, "paths"):
        record = common(row)
        closed = row.get("closed")
        if not isinstance(closed, bool):
            raise ValueError("path closed must be boolean")
        normalized, vertices = fillet_vertices(row.get("points"), closed, transform)
        entity = model.add_lwpolyline(vertices, format="xyb", close=closed, dxfattribs={"layer": record["layer"]})
        record.update(points=row["points"], normalized_points=normalized, dxf_vertices=vertices, closed=closed)
        register(entity, record)
    for row in _rows(data, "circles"):
        record = common(row)
        center = source_point(row.get("center"), "circle center")
        radius = positive_number(row.get("radius"), "circle radius")
        model_radius = radius*transform.scale
        if not math.isfinite(model_radius) or model_radius == 0:
            raise ValueError("transformed circle radius must be positive and finite")
        entity = model.add_circle(transform.forward(center), model_radius, dxfattribs={"layer": record["layer"]})
        record.update(center=center, radius=radius, points=[center])
        register(entity, record)
    for row in _rows(data, "texts"):
        record = common(row)
        position = source_point(row.get("position"), "text position")
        value = row.get("text")
        if not isinstance(value, str) or not value or any(c in "\n\r\x00" for c in value):
            raise ValueError("text must be a nonempty single line")
        height = positive_number(row.get("height"), "text height")
        model_height = height*transform.scale
        if not math.isfinite(model_height) or model_height == 0:
            raise ValueError("transformed text height must be positive and finite")
        angle = finite_number(row.get("rotation", 0), "text rotation")
        rotation = math.degrees(math.atan2(transform.b, transform.a)) + (-angle if transform.source_y_down else angle)
        entity = model.add_text(value, dxfattribs={"layer": record["layer"], "height": model_height,
                                                 "rotation": rotation % 360, "style": "TY_SITE_TEXT"})
        entity.dxf.insert = transform.forward(position)
        record.update(text=value, position=position, height=height, rotation=angle, points=[position])
        register(entity, record)
    if not records:
        raise ValueError("at least one geometry object is required")
    index = {
        "schema_version": 1,
        "unit": "mm",
        "source_y_down": transform.source_y_down,
        "transform": transform.as_dict(),
        "calibration_status": declared_calibration,
        "calibration_verification": "not_performed_by_geometry_tool",
        "geometry_only": True,
        "effective_calibration_status": "unverified",
        "objects": records,
        "limits": [
            "Explicit reviewed geometry only; no image recognition or hidden-edge inference.",
            "No calibration or source-coverage acceptance is performed.",
            "Handles refer to this export; use TY_SITE_PLAN XDATA source_id after host conversion.",
            "Font availability and host rendering require separate checks.",
        ],
    }
    return doc, index


def _digest(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024*1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _source_hashes(data, input_path):
    result = {"source_image_path": None, "source_image_sha256": None,
              "source_image_hash_verification": "not_provided"}
    expected = data.get("source_image_sha256")
    if expected is not None:
        if not isinstance(expected, str) or len(expected) != 64 or any(c not in "0123456789abcdefABCDEF" for c in expected):
            raise ValueError("source_image_sha256 must have 64 hexadecimal characters")
        expected = expected.lower()
    supplied = data.get("source_image")
    if supplied is None:
        if expected is not None:
            result.update(source_image_sha256=expected, source_image_hash_verification="not_performed")
        return result
    if not isinstance(supplied, str) or not supplied:
        raise ValueError("source_image must be a path")
    source = Path(supplied)
    if not source.is_absolute():
        source = input_path.parent/source
    source = source.resolve()
    actual = _digest(source)
    if expected is not None and expected != actual:
        raise ValueError("source image SHA256 does not match")
    result.update(source_image_path=str(source), source_image_sha256=actual, source_image_hash_verification="verified")
    return result


def generate(input_path, out_path, index_path=None):
    """Validate and stage both outputs, then publish without overwriting."""
    import ezdxf

    input_path, out_path = Path(input_path).resolve(), Path(out_path).resolve()
    index_path = Path(index_path).resolve() if index_path else out_path.with_name(out_path.stem+"_sources.json")
    if out_path == index_path or out_path.suffix.lower() != ".dxf" or index_path.suffix.lower() != ".json":
        raise ValueError("outputs must be different .dxf and .json files")
    if out_path.exists() or index_path.exists():
        raise FileExistsError("output already exists; choose new output paths")
    raw = input_path.read_bytes()
    data = json.loads(raw.decode("utf-8-sig"))
    doc, index = build_document(data)
    index.update(_source_hashes(data, input_path))
    index["geometry_only"] = index["source_image_hash_verification"] != "verified"
    index["input_path"] = str(input_path)
    index["input_sha256"] = hashlib.sha256(raw).hexdigest()
    index["dxf_path"] = str(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    index_path.parent.mkdir(parents=True, exist_ok=True)
    created = []
    with tempfile.TemporaryDirectory(prefix=".site_geometry_", dir=out_path.parent) as stage_name:
        staged_dxf, staged_index = Path(stage_name)/"drawing.dxf", Path(stage_name)/"sources.json"
        doc.saveas(staged_dxf)
        reread = ezdxf.readfile(staged_dxf)
        if reread.dxfversion != "AC1032" or reread.units != 4 or len(reread.modelspace()) != len(index["objects"]):
            raise ValueError("staged DXF failed format read-back")
        index["dxf_sha256"] = _digest(staged_dxf)
        staged_index.write_text(json.dumps(index, ensure_ascii=False, indent=2, allow_nan=False)+"\n",
                                encoding="utf-8", newline="\n")
        try:
            for source, target in ((staged_dxf, out_path), (staged_index, index_path)):
                with target.open("xb") as stream:
                    created.append(target)
                    with source.open("rb") as reader:
                        shutil.copyfileobj(reader, stream)
                    stream.flush()
                    os.fsync(stream.fileno())
        except BaseException:
            for target in reversed(created):
                target.unlink(missing_ok=True)
            raise
    return index


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("geometry", type=Path)
    parser.add_argument("--out", type=Path, required=True, help="new R2018 millimeter DXF")
    parser.add_argument("--index", type=Path, help="new provenance JSON, default <stem>_sources.json")
    args = parser.parse_args()
    try:
        index = generate(args.geometry, args.out, args.index)
        print(json.dumps({"status": "geometry_generated_review_required", "objects": len(index["objects"]),
                          "dxf": index["dxf_path"], "input_sha256": index["input_sha256"],
                          "dxf_sha256": index["dxf_sha256"]}, ensure_ascii=False))
        return 0
    except (ValueError, KeyError, TypeError, OSError, ArithmeticError) as error:
        print(json.dumps({"error": str(error)}, ensure_ascii=False))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
