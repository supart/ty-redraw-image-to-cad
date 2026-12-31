#!/usr/bin/env python3
"""Review a hash-bound source image against a final readback DXF. No CAD is launched."""
from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import math
from pathlib import Path

import ezdxf
from PIL import Image, ImageDraw, ImageFont

from calibrate import point, positive, write_json_new
from site_plan_geometry import SimilarityTransform

TAU = 2 * math.pi
SUPPORTED = {"LINE", "ARC", "CIRCLE", "LWPOLYLINE", "TEXT", "MTEXT"}
PALETTE = ("#bd2544", "#007580", "#643fc0", "#b65300", "#2161ad", "#347d34")


def sha256(path):
    h = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def finite(value, label):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"{label} must be finite")
    return float(value)


def identifier(value, label):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label} must be nonempty text")
    return value


def object_rows(value, label):
    if not isinstance(value, list) or any(not isinstance(row, dict) for row in value):
        raise ValueError(f"{label} must be an array of objects")
    return value


def rectangle(value, size, label):
    if not isinstance(value, list) or len(value) != 4:
        raise ValueError(f"{label} must be [left, top, right, bottom]")
    box = tuple(finite(v, label) for v in value)
    if not (0 <= box[0] < box[2] <= size[0] and 0 <= box[1] < box[3] <= size[1]):
        raise ValueError(f"{label} must be nonempty and inside the source image")
    return box


def bound_file(entry, base, label):
    if not isinstance(entry, dict):
        raise ValueError(f"{label} must contain path and sha256")
    p = Path(entry["path"])
    p = (p if p.is_absolute() else base / p).resolve(strict=True)
    expected = entry["sha256"]
    if not isinstance(expected, str) or len(expected) != 64 or sha256(p) != expected.lower():
        raise ValueError(f"{label} SHA256 mismatch")
    return p, expected.lower()


def arc(center, start, sweep, segment):
    radius = math.dist(center, start)
    return {"kind": "arc", "center": center, "radius": radius, "start": start,
            "angle": math.atan2(start[1] - center[1], start[0] - center[0]),
            "sweep": sweep, "segment": segment}


def primitives(entity, transform):
    """Source-pixel primitives with original polyline segment indexes, including bulges."""
    kind = entity.dxftype()
    extrusion = tuple(entity.dxf.get("extrusion", (0, 0, 1)))
    if any(abs(a - b) > 1e-10 for a, b in zip(extrusion, (0, 0, 1))):
        raise ValueError("non-default extrusion requires host review")
    if kind == "LINE":
        elevations = (entity.dxf.start.z, entity.dxf.end.z)
    elif kind in ("ARC", "CIRCLE"):
        elevations = (entity.dxf.center.z,)
    elif kind == "LWPOLYLINE":
        elevations = (entity.dxf.elevation,)
    elif kind in ("TEXT", "MTEXT"):
        elevations = (entity.dxf.insert.z,)
    else:
        elevations = ()
    if any(not math.isfinite(v) or abs(v) > 1e-10 for v in elevations):
        raise ValueError("nonzero Z/elevation requires host review; XY projection was not performed")
    inv = transform.inverse
    direction = -1 if transform.source_y_down else 1
    if kind == "LINE":
        return [{"kind": "line", "start": inv(tuple(entity.dxf.start)[:2]),
                 "end": inv(tuple(entity.dxf.end)[:2]), "segment": 0}]
    if kind in ("ARC", "CIRCLE"):
        c = entity.dxf.center
        r = positive(entity.dxf.radius, "radius")
        theta = math.radians(entity.dxf.start_angle) if kind == "ARC" else 0.0
        sweep = math.radians((entity.dxf.end_angle - entity.dxf.start_angle) % 360) if kind == "ARC" else TAU
        if sweep <= 1e-12:
            raise ValueError("zero sweep arc")
        start = (c.x + r * math.cos(theta), c.y + r * math.sin(theta))
        return [arc(inv(tuple(c)[:2]), inv(start), sweep * direction, 0)]
    if kind != "LWPOLYLINE":
        return []
    vertices = list(entity.get_points("xyb"))
    result = []
    pairs = list(zip(vertices, vertices[1:] + ([vertices[0]] if entity.closed and vertices else [])))
    for i, (a, b) in enumerate(pairs):
        p, q, bulge = tuple(a[:2]), tuple(b[:2]), float(a[2])
        if not all(math.isfinite(v) for v in (*p, *q, bulge)):
            raise ValueError("nonfinite polyline geometry")
        if abs(bulge) < 1e-14:
            result.append({"kind": "line", "start": inv(p), "end": inv(q), "segment": i})
        else:
            dx, dy = q[0] - p[0], q[1] - p[1]
            if math.hypot(dx, dy) <= 1e-14:
                raise ValueError("coincident bulged endpoints")
            f = (1 - bulge * bulge) / (4 * bulge)
            c = ((p[0] + q[0]) / 2 - dy * f, (p[1] + q[1]) / 2 + dx * f)
            result.append(arc(inv(c), inv(p), 4 * math.atan(bulge) * direction, i))
    return result


def flatten(primitive, tolerance, budget):
    if primitive["kind"] == "line":
        return [primitive["start"], primitive["end"]]
    r = primitive["radius"]
    step = 2 * math.acos(max(-1, min(1, 1 - tolerance / r))) if r else TAU
    n = max(2, math.ceil(abs(primitive["sweep"]) / max(step, 1e-8)))
    if n + 1 > budget:
        raise ValueError("curve display segment budget exceeded")
    c = primitive["center"]
    return [(c[0] + r * math.cos(primitive["angle"] + primitive["sweep"] * k / n),
             c[1] + r * math.sin(primitive["angle"] + primitive["sweep"] * k / n)) for k in range(n + 1)]


def nearest(q, primitive):
    """Analytic distance in source pixels. Endpoints are considered explicitly."""
    if primitive["kind"] == "line":
        a, b = primitive["start"], primitive["end"]
        dx, dy = b[0] - a[0], b[1] - a[1]
        denom = dx * dx + dy * dy
        t = max(0, min(1, ((q[0] - a[0]) * dx + (q[1] - a[1]) * dy) / denom)) if denom else 0
        foot = (a[0] + t * dx, a[1] + t * dy)
        tangent = (dx, dy)
    else:
        c, r, sweep = primitive["center"], primitive["radius"], primitive["sweep"]
        angle = math.atan2(q[1] - c[1], q[0] - c[0])
        travel = ((angle - primitive["angle"]) * (1 if sweep > 0 else -1)) % TAU
        if travel <= abs(sweep) + 1e-10:
            theta = angle
        else:
            candidates = [primitive["angle"], primitive["angle"] + sweep]
            theta = min(candidates, key=lambda a: math.dist(q, (c[0] + r * math.cos(a), c[1] + r * math.sin(a))))
        foot = (c[0] + r * math.cos(theta), c[1] + r * math.sin(theta))
        tangent = (-math.sin(theta), math.cos(theta))
    return math.dist(q, foot), foot, tangent


def sample_distance(sample, candidates):
    q = point(sample["source"])
    segment_range = sample.get("segments")
    if segment_range is not None:
        if (not isinstance(segment_range, list) or len(segment_range) != 2
                or any(type(v) is not int or v < 0 for v in segment_range) or segment_range[0] > segment_range[1]):
            raise ValueError("segments must be inclusive [first,last] original segment indexes")
        available = {p["segment"] for p in candidates}
        if any(i not in available for i in range(segment_range[0], segment_range[1] + 1)):
            raise ValueError("sample refers to nonexistent segment")
        candidates = [p for p in candidates if segment_range[0] <= p["segment"] <= segment_range[1]]
    tangent = point(sample["tangent"]) if "tangent" in sample else None
    if tangent and math.hypot(*tangent) == 0:
        raise ValueError("sample tangent must be nonzero")
    angle_limit = finite(sample.get("max_tangent_deg", 30), "max_tangent_deg")
    if not 0 <= angle_limit <= 90:
        raise ValueError("max_tangent_deg must be in [0,90]")
    window = sample.get("search_window")
    matches = []
    for primitive in candidates:
        distance, foot, vector = nearest(q, primitive)
        if window is not None and not (window[0] <= foot[0] <= window[2] and window[1] <= foot[1] <= window[3]):
            continue
        angle = None
        if tangent:
            denom = math.hypot(*vector) * math.hypot(*tangent)
            angle = math.degrees(math.acos(min(1, abs(sum(a*b for a, b in zip(vector, tangent))) / denom))) if denom else 90
            if angle > angle_limit:
                continue
        matches.append((distance, foot, primitive["segment"], angle))
    if not matches:
        return {"status": "review_required", "reason": "no_match_in_bound_object_window_and_direction"}
    distance, foot, segment, angle = min(matches, key=lambda row: row[0])
    return {"status": "measured", "distance_px": distance, "nearest_source": foot,
            "segment": segment, "tangent_difference_deg": angle}


def quantile(values, fraction):
    values = sorted(values)
    pos = (len(values) - 1) * fraction
    a, b = math.floor(pos), math.ceil(pos)
    return values[a] + (values[b] - values[a]) * (pos - a)


def statistics(rows):
    out = {}
    for kind in ("holdout", "review", "construction"):
        values = [r["distance_px"] for r in rows if r["kind"] == kind and r["status"] == "measured"]
        out[kind] = {"count": len(values), "mean_px": sum(values) / len(values) if values else None,
                     "p95_px": quantile(values, .95) if values else None, "max_px": max(values) if values else None}
    return out


def font_for(config, base, size):
    options = config.get("options", {})
    if not isinstance(options, dict):
        raise ValueError("options must be an object")
    specified = options.get("font_path")
    if specified:
        p = Path(specified)
        return ImageFont.truetype(str(p if p.is_absolute() else base / p), size)
    for name in ("simhei.ttf", "msyh.ttc", "DejaVuSans.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            pass
    return ImageFont.load_default()


def text_image(entity, transform, zoom, config, base):
    kind = entity.dxftype()
    content = entity.dxf.text if kind == "TEXT" else entity.plain_text()
    height = (entity.dxf.height if kind == "TEXT" else entity.dxf.char_height) / transform.scale
    size = max(2, min(1000, round(height * zoom * 1.15)))
    font = font_for(config, base, size)
    box = font.getbbox(content or " ")
    lines = content.splitlines() or [""]
    width = min(20000, max(1, max(font.getlength(line) for line in lines) + size))
    ht = min(20000, max(1, len(lines) * size * 1.35 + size))
    tile = Image.new("RGBA", (math.ceil(width), math.ceil(ht)), (255, 255, 255, 0))
    ImageDraw.Draw(tile).multiline_text((size / 2, size / 2 - min(0, box[1])), content, font=font, fill="#30265c", spacing=0)
    angle = math.radians(entity.dxf.get("rotation", 0))
    if kind == "MTEXT":
        try:
            angle = math.radians(entity.get_rotation())
        except AttributeError:
            pass
    # Derive screen direction through the same inverse transform, including reflection.
    anchor_model = entity.dxf.insert
    if kind == "TEXT" and entity.dxf.get("halign", 0) in (1, 2, 4):
        anchor_model = entity.dxf.align_point
    p = transform.inverse(tuple(anchor_model)[:2])
    v = transform.inverse((anchor_model.x + math.cos(angle), anchor_model.y + math.sin(angle)))
    screen_angle = math.degrees(math.atan2(v[1] - p[1], v[0] - p[0]))
    tile = tile.rotate(-screen_angle, resample=Image.Resampling.BICUBIC, expand=True)
    return tile, p


def dash_line(draw, points, pattern, color, width, zoom, state=None):
    if not pattern:
        draw.line([(x * zoom, y * zoom) for x, y in points], fill=color, width=width)
        return (0, 0)
    index, used = state or (0, 0)
    for a, b in zip(points, points[1:]):
        length = math.dist(a, b)
        done = 0
        while done < length - 1e-10:
            step = min(pattern[index] - used, length - done)
            if step <= 1e-10:
                index, used = (index + 1) % len(pattern), 0
                continue
            if index % 2 == 0:
                p = tuple((a[j] + (b[j] - a[j]) * done / length) * zoom for j in (0, 1))
                q = tuple((a[j] + (b[j] - a[j]) * (done + step) / length) * zoom for j in (0, 1))
                draw.line((p, q), fill=color, width=width)
            done += step
            used += step
            if used >= pattern[index] - 1e-10:
                index, used = (index + 1) % len(pattern), 0
    return index, used


def save_pdf(image, path):
    image.convert("RGB").save(path, "PDF", resolution=180)


def review(config_path, output):
    config_path = Path(config_path).resolve(strict=True)
    config_bytes = config_path.read_bytes()
    config_sha = hashlib.sha256(config_bytes).hexdigest()
    config = json.loads(config_bytes.decode("utf-8-sig"))
    if not isinstance(config, dict) or config.get("schema_version") != 1:
        raise ValueError("review schema_version=1 required")
    output = Path(output).resolve()
    if output.exists() or not output.parent.is_dir():
        raise ValueError("out-dir must be new and its parent must exist")
    base = config_path.parent
    source, source_sha = bound_file(config["source"], base, "source")
    readback, dxf_sha = bound_file(config["readback"], base, "readback")
    transform = SimilarityTransform.from_data(config)
    calibration = config.get("calibration_status")
    if calibration not in ("unverified", "checked"):
        raise ValueError("calibration_status must explicitly be unverified or checked (caller declaration)")
    source_bytes = source.read_bytes()
    if hashlib.sha256(source_bytes).hexdigest() != source_sha:
        raise ValueError("source changed after hash preflight")
    with Image.open(io.BytesIO(source_bytes)) as im:
        image = im.convert("RGB")
    doc = ezdxf.readfile(readback)
    if doc.units != 4:
        raise ValueError("readback DXF must declare millimetres (INSUNITS=4)")
    options = config.get("options", {})
    if not isinstance(options, dict):
        raise ValueError("options must be an object")
    opacity = finite(options.get("source_opacity", .59), "source_opacity")
    if not 0 <= opacity <= 1:
        raise ValueError("source_opacity must be in [0,1]")
    tolerance = positive(options.get("flatten_tolerance_px", .05), "flatten_tolerance_px")
    zoom = options.get("zoom", 2)
    if type(zoom) is not int or not 1 <= zoom <= 4 or image.width * image.height * zoom**2 > 80_000_000:
        raise ValueError("zoom must be 1..4 and output must stay below 80 million pixels")
    budget = options.get("max_display_vertices", 200000)
    if type(budget) is not int or budget < 100:
        raise ValueError("max_display_vertices must be an integer >=100")
    excludes = options.get("exclude_layers", ["SHEET"])
    if not isinstance(excludes, list) or any(not isinstance(s, str) for s in excludes):
        raise ValueError("exclude_layers must be a string array")
    entities = {e.dxf.handle: e for e in doc.modelspace() if e.dxf.layer not in excludes}
    geometry, skipped, all_flat = {}, [], {}
    used = 0
    for handle, entity in entities.items():
        if entity.dxftype() not in SUPPORTED:
            skipped.append({"handle": handle, "type": entity.dxftype(), "reason": "unsupported_overlay_entity"})
            continue
        try:
            geometry[handle] = primitives(entity, transform)
            all_flat[handle] = [flatten(p, tolerance, budget) for p in geometry[handle]]
            used += sum(len(p) for p in all_flat[handle])
            if used > budget:
                raise ValueError("total display vertex budget exceeded")
        except ValueError as error:
            geometry.pop(handle, None)
            all_flat.pop(handle, None)
            skipped.append({"handle": handle, "type": entity.dxftype(), "reason": str(error)})
    evidence = object_rows(config.get("evidence", []), "evidence")
    bindings, constructions = {}, set()
    for row in evidence:
        ident = identifier(row.get("id"), "evidence id")
        handle = identifier(row.get("handle"), "evidence handle").upper()
        if ident in bindings or handle not in entities:
            raise ValueError(f"duplicate evidence id or missing final handle: {ident}/{handle}")
        entity = entities[handle]
        if row.get("type") != entity.dxftype() or row.get("layer") != entity.dxf.layer:
            raise ValueError(f"evidence type/layer mismatch: {ident}")
        if entity.has_xdata("TY_SITE_PLAN"):
            stable = [tag.value for tag in entity.get_xdata("TY_SITE_PLAN") if tag.code == 1000]
            if stable and stable[0] != ident:
                raise ValueError(f"stable XDATA id mismatch: {ident}")
        if "source_crop" in row:
            rectangle(row["source_crop"], image.size, "source_crop")
        elif handle not in geometry:
            raise ValueError(f"unsupported bound entity requires explicit source_crop: {ident}")
        constructions.update(point(p) for p in row.get("construction_points", []))
        bindings[ident] = {**row, "handle": handle}
    samples, sample_ids = [], set()
    for row in object_rows(config.get("samples", []), "samples"):
        ident = identifier(row.get("id"), "sample id")
        if ident in sample_ids:
            raise ValueError("duplicate sample id")
        sample_ids.add(ident)
        if row.get("kind") not in ("holdout", "review", "construction"):
            raise ValueError("sample kind must explicitly be holdout, review or construction")
        if row.get("evidence_id") not in bindings:
            raise ValueError("sample must bind an evidence id")
        q = point(row["source"])
        if not (0 <= q[0] < image.width and 0 <= q[1] < image.height):
            raise ValueError("sample source point outside image")
        if row["kind"] == "holdout" and q in constructions:
            raise ValueError("holdout sample reuses a construction point")
        if "search_window" in row:
            window = rectangle(row["search_window"], image.size, "search_window")
            if not (window[0] <= q[0] <= window[2] and window[1] <= q[1] <= window[3]):
                raise ValueError("sample must be inside its search_window")
        handle = bindings[row["evidence_id"]]["handle"]
        result = sample_distance(row, geometry.get(handle, []))
        samples.append({**row, "handle": handle, **result})
    coverage = object_rows(config.get("coverage", []), "coverage")
    issue_ids, region_ids = set(), set()
    for row in coverage:
        ident = identifier(row.get("id"), "coverage id")
        if ident in region_ids:
            raise ValueError("duplicate coverage id")
        region_ids.add(ident)
        rectangle(row["box"], image.size, "coverage box")
        if any(row.get(k) not in ("checked", "pending") for k in ("source_to_cad", "cad_to_source")):
            raise ValueError("coverage requires separate source_to_cad and cad_to_source states")
    issues = object_rows(config.get("issues", []), "issues")
    for row in issues:
        ident = identifier(row.get("id"), "issue id")
        if ident in issue_ids:
            raise ValueError("duplicate issue id")
        issue_ids.add(ident)
        identifier(row.get("reason"), "issue reason")
        q = point(row["source"])
        if not (0 <= q[0] < image.width and 0 <= q[1] < image.height):
            raise ValueError("issue outside source image")
    if sha256(config_path) != config_sha:
        raise ValueError("config changed after parsing; discard this review request")
    # Everything above is preflight. Only now create the new output directory.
    output.mkdir()
    try:
        (output / "crops").mkdir()
        canvas = Image.blend(Image.new("RGB", image.size, "white"), image, opacity)
        canvas = canvas.resize((image.width * zoom, image.height * zoom), Image.Resampling.LANCZOS).convert("RGBA")
        draw = ImageDraw.Draw(canvas)
        layer_colors = {layer: PALETTE[i % len(PALETTE)] for i, layer in enumerate(sorted({e.dxf.layer for e in entities.values()}))}
        display_notes, text_bounds = [], {}
        for handle, entity in entities.items():
            if handle not in geometry:
                continue
            if entity.dxftype() in ("TEXT", "MTEXT"):
                try:
                    tile, anchor = text_image(entity, transform, zoom, config, base)
                    # CAD font metrics and justification are deliberately not certified here.
                    canvas.alpha_composite(tile, (round(anchor[0] * zoom - tile.width / 2),
                                                  round(anchor[1] * zoom - tile.height / 2)))
                    text_bounds[handle] = [anchor[0] - tile.width / (2*zoom),
                                           anchor[1] - tile.height / (2*zoom),
                                           anchor[0] + tile.width / (2*zoom),
                                           anchor[1] + tile.height / (2*zoom)]
                except (ValueError, OSError) as error:
                    skipped.append({"handle": handle, "type": entity.dxftype(), "reason": "text_render: " + str(error)})
                continue
            ltype = entity.dxf.get("linetype", "BYLAYER")
            if ltype.upper() == "BYLAYER":
                ltype = doc.layers.get(entity.dxf.layer).dxf.linetype
            pattern = ()
            try:
                lt = doc.linetypes.get(ltype)
                raw_pattern = lt.simplified_line_pattern()
                pattern = tuple(max(abs(float(v)) * entity.dxf.get("ltscale", 1) * doc.header.get("$LTSCALE", 1)
                                    / transform.scale, .15) for v in raw_pattern)
                if len(pattern) % 2:
                    pattern = pattern + pattern
                if getattr(lt, "pattern_tags", None) and lt.pattern_tags.is_complex_type():
                    display_notes.append("Complex linetype reduced to its simple dash pattern.")
            except (ezdxf.DXFTableEntryError, AttributeError, TypeError, ValueError):
                display_notes.append(f"Linetype {ltype} rendered continuous.")
            state = None
            for points in all_flat[handle]:
                state = dash_line(draw, points, pattern, layer_colors[entity.dxf.layer], max(1, zoom), zoom, state)
                if entity.dxftype() == "LWPOLYLINE" and not (entity.dxf.flags & 128):
                    state = None
        label_font = font_for(config, base, 11 * zoom)
        for row in issues:
            x, y = (v * zoom for v in row["source"])
            draw.ellipse((x - 5*zoom, y - 5*zoom, x + 5*zoom, y + 5*zoom), outline="#ac143a", width=zoom)
            draw.text((x + 6*zoom, y - 15*zoom), row["id"], font=label_font, fill="#ac143a")
        canvas.convert("RGB").save(output / "overlay.png")
        save_pdf(canvas, output / "overlay.pdf")
        pages = []
        for row in coverage:
            box = tuple(row["box"])
            left = image.crop(box)
            right = canvas.crop(tuple(round(v * zoom) for v in box)).convert("RGB")
            page = Image.new("RGB", (2400, 1500), "white")
            g = ImageDraw.Draw(page)
            g.text((50, 24), row["id"] + "   source / readback overlay", font=font_for(config, base, 28), fill="#23394d")
            for i, crop in enumerate((left, right)):
                crop.thumbnail((1120, 1340), Image.Resampling.LANCZOS)
                page.paste(crop, (40 + i * 1190 + (1120-crop.width)//2, 100 + (1340-crop.height)//2))
            pages.append(page)
        if pages:
            pages[0].save(output / "details.pdf", "PDF", save_all=True, append_images=pages[1:], resolution=180)
        source_rows = []
        for i, (ident, row) in enumerate(bindings.items()):
            handle = row["handle"]
            box = row.get("source_crop")
            if box is None:
                pts = [p for path in all_flat.get(handle, []) for p in path]
                if handle in text_bounds:
                    bounds = text_bounds[handle]
                    pts = [bounds[:2], bounds[2:]]
                elif not pts:
                    p = transform.inverse(tuple(entities[handle].dxf.insert)[:2])
                    pts = [p]
                box = [max(0, math.floor(min(p[0] for p in pts) - 6)),
                       max(0, math.floor(min(p[1] for p in pts) - 6)),
                       min(image.width, math.ceil(max(p[0] for p in pts) + 7)),
                       min(image.height, math.ceil(max(p[1] for p in pts) + 7))]
            crop_path = None
            if box[0] < box[2] and box[1] < box[3]:
                crop_path = f"crops/{i+1:05}.png"
                image.crop(tuple(box)).save(output / crop_path)
            source_rows.append({**row, "source_crop": box, "crop_file": crop_path})
        with (output / "object_sources.csv").open("x", encoding="utf-8-sig", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow(["id", "handle", "layer", "type", "source_crop", "crop_file"])
            for row in source_rows:
                writer.writerow([row[k] if k != "source_crop" else json.dumps(row[k]) for k in
                                 ("id", "handle", "layer", "type", "source_crop", "crop_file")])
        with (output / "samples.csv").open("x", encoding="utf-8-sig", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow(["id", "evidence_id", "handle", "kind", "source_x", "source_y", "distance_px", "status", "segment", "revisions"])
            for row in samples:
                writer.writerow([row["id"], row["evidence_id"], row["handle"], row["kind"], *row["source"],
                                 row.get("distance_px"), row["status"], row.get("segment"),
                                 json.dumps(row.get("revisions", []), ensure_ascii=False)])
        if sha256(source) != source_sha or sha256(readback) != dxf_sha or sha256(config_path) != config_sha:
            raise ValueError("input changed during review; discard outputs")
        report = {
            "schema_version": 1, "status": "review_required", "source": {"path": str(source), "sha256": source_sha},
            "readback": {"path": str(readback), "sha256": dxf_sha}, "config_sha256": config_sha,
            "dxf_version": doc.dxfversion, "units": doc.units, "model_entities_included": len(entities),
            "transform": config["transform"], "source_y_down": transform.source_y_down,
            "calibration_status": calibration, "calibration_evidence": "caller_declared_not_verified_by_this_tool",
            "statistics": statistics(samples), "samples": samples, "evidence": source_rows, "coverage": coverage,
            "issues": issues, "skipped": skipped, "unbound_model_handles": sorted(set(entities) - {r["handle"] for r in bindings.values()}),
            "source_coverage": "not_verified", "native_acceptance": "not_performed", "input_unchanged": True,
            "display_tolerance_px": tolerance, "display_vertices": used,
            "display_notes": sorted(set(display_notes)),
            "limitations": [
                "Manual object bindings and coverage declarations are not semantic recognition or whole-sheet acceptance.",
                "Distances are analytic source-pixel distances to the bound object/segment, not survey accuracy.",
                "Holdout labels are caller declarations. Revision history is retained; historical independence is not proven.",
                "TEXT/MTEXT are approximate font/justification previews, including rotated text. Review the final DWG PDF for typography.",
                "Overlay colours and widths are review styles. Complex linetypes, dash phase, CAD text layout and clipping can differ.",
                "Only supported model-space entities are drawn. Skipped entities and excluded layers require separate review.",
                "An overlay PDF is a raster comparison document and does not replace the PDF plotted from the final DWG.",
            ],
            "outputs": ["overlay.png", "overlay.pdf", "object_sources.csv", "samples.csv", "report.json"]
                       + (["details.pdf"] if pages else []),
        }
        write_json_new(output / "report.json", report)
        return report
    except Exception as error:
        write_json_new(output / "REVIEW_INCOMPLETE.json", {"status": "incomplete_do_not_deliver", "error": str(error)})
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path)
    parser.add_argument("--out-dir", type=Path, required=True)
    args = parser.parse_args()
    try:
        report = review(args.config, args.out_dir)
        print(json.dumps({"status": report["status"], "output": str(args.out_dir.resolve()),
                          "statistics": report["statistics"], "skipped": report["skipped"]}, ensure_ascii=False))
        return 1  # Successful review generation still requires source/native visual acceptance.
    except (ValueError, KeyError, TypeError, OSError, ezdxf.DXFError) as error:
        print(json.dumps({"error": str(error)}, ensure_ascii=False))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
