#!/usr/bin/env python3
"""Read-only DXF audit. Findings are candidates; native/source acceptance is separate."""
from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
import math
from pathlib import Path

import ezdxf
from ezdxf.lldxf.extendedtags import ExtendedTags
from ezdxf.lldxf.tags import group_tags
from ezdxf.lldxf.tagwriter import TagCollector

from calibrate import positive, write_json_new


def sha256(path):
    h = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def intersection(a, b, c, d, eps):
    """Return crossing/touch/overlap for 2D segments, or None."""
    la, lb = math.dist(a, b), math.dist(c, d)
    if min(la, lb) <= eps:
        return None
    def signed(p, q, r):
        return ((q[0]-p[0])*(r[1]-p[1]) - (q[1]-p[1])*(r[0]-p[0])) / math.dist(p, q)
    def sign(v):
        return 0 if abs(v) <= eps else (1 if v > 0 else -1)
    x, y, z, w = signed(a, b, c), signed(a, b, d), signed(c, d, a), signed(c, d, b)
    if all(abs(v) <= eps for v in (x, y, z, w)):
        u = ((b[0]-a[0])/la, (b[1]-a[1])/la)
        proj = sorted((sum((p[k]-a[k])*u[k] for k in (0, 1)) for p in (c, d)))
        overlap = min(la, proj[1]) - max(0, proj[0])
        return "overlap" if overlap > eps else ("touch" if overlap >= -eps else None)
    if all(max(min(a[k], b[k]), min(c[k], d[k])) <= min(max(a[k], b[k]), max(c[k], d[k])) + eps for k in (0, 1)) and sign(x)*sign(y) <= 0 and sign(z)*sign(w) <= 0:
        return "crossing" if sign(x)*sign(y) < 0 and sign(z)*sign(w) < 0 else "touch"
    return None


def self_intersections(points, closed, eps):
    segments = list(zip(points, points[1:] + ([points[0]] if closed else [])))
    found = []
    for i, (a, b) in enumerate(segments):
        for j in range(i + 1, len(segments)):
            kind = intersection(a, b, *segments[j], eps)
            adjacent = j == i+1 or (closed and i == 0 and j == len(segments)-1)
            if kind and (not adjacent or kind == "overlap"):
                found.append({"segments": [i, j], "kind": kind})
    return found


def reference_path_issue(dim, handles):
    """Resolve an in-drawing object path from the dimension's space through any INSERTs."""
    if not handles:
        return "missing_geometry_reference"
    doc = dim.doc
    owner = dim.dxf.owner
    for index, handle in enumerate(handles):
        entity = doc.entitydb.get(handle)
        if entity is None or not entity.is_alive:
            return "unresolved_geometry_handle"
        if entity.dxf.get("owner") != owner:
            return "geometry_outside_referenced_container"
        if index == len(handles) - 1:
            if entity.dxftype() not in ("LINE", "LWPOLYLINE", "POLYLINE", "ARC", "CIRCLE", "ELLIPSE", "SPLINE"):
                return "geometry_type_requires_native_review"
        else:
            if entity.dxftype() != "INSERT":
                return "invalid_nested_reference"
            block = doc.blocks.get(entity.dxf.name)
            if block is None or block.block.is_xref or block.block.is_xref_overlay:
                return "block_requires_native_review"
            owner = block.block_record_handle
    return None


def linear_association(dim):
    """Read the dimension's own association object. Geometry edits are tested separately in CAD."""
    result = {"status": "review_required"}
    ext = dim.get_extension_dict() if dim.has_extension_dict else None
    obj = ext.get("ACAD_DIMASSOC") if ext is not None else None
    if obj is None or isinstance(obj, str) or obj.dxftype() != "DIMASSOC":
        return {**result, "reason": "association_object_missing"}
    result["handle"] = obj.dxf.handle
    if obj.dxf.owner != ext.dictionary.dxf.handle:
        return {**result, "reason": "association_owner_mismatch"}
    raw = TagCollector.dxftags(obj, dxfversion=dim.doc.dxfversion)
    try:
        tags = ExtendedTags(raw).get_subclass("AcDbDimAssoc")
    except ezdxf.DXFKeyError:
        return {**result, "reason": "association_subclass_missing"}
    if tags.get_first_value(330, None) != dim.dxf.handle:
        return {**result, "reason": "dimension_backlink_mismatch"}
    result["flags"] = tags.get_first_value(90, 0)
    if result["flags"] != 3:
        return {**result, "reason": "expected_two_linear_reference_flags"}
    if tags.get_first_value(70, 0):
        return {**result, "reason": "trans_spatial_reference_requires_native_review"}
    points = list(group_tags(tags, splitcode=1))
    if len(points) != 2:
        return {**result, "reason": "expected_two_point_records"}
    result["paths"] = []
    for index, point in enumerate(points, start=1):
        path = [tag.value for tag in point.find_all(331)]
        result["paths"].append(path)
        snap = point.get_first_value(72, 0)
        if (point[0].value != "AcDbOsnapPointRef" or snap not in (1, 2, 10, 13)
                or point.has_tag(301) or point.has_tag(302) or point.has_tag(332)
                or point.get_first_value(75, 0)):
            return {**result, "reason": "point_reference_requires_native_review", "point": index}
        reason = reference_path_issue(dim, path)
        if reason:
            return {**result, "reason": reason, "point": index}
    result["status"] = "two_paths_resolved"
    return result


def audit(path, *, tolerance=1e-6, short_threshold=1.0, checks=None, max_poly_segments=1000,
          linear_associations=False, curve_checks=False, curve_max_primitives=20000,
          curve_max_pairs=200000, curve_max_findings=2000):
    tolerance = positive(tolerance, "tolerance")
    short_threshold = positive(short_threshold, "short_threshold")
    if short_threshold < tolerance:
        raise ValueError("short_threshold must be >= tolerance")
    if not isinstance(max_poly_segments, int) or max_poly_segments < 3:
        raise ValueError("max_poly_segments must be >= 3")
    if checks is None:
        checks = {}
    if not isinstance(checks, dict):
        raise ValueError("checks JSON root must be an object")
    path = Path(path).resolve(strict=True)
    if path.suffix.lower() != ".dxf":
        raise ValueError("Input must be DXF; this tool does not open DWG")
    before = sha256(path)
    if checks and checks.get("dxf_sha256") != before:
        raise ValueError("checks dxf_sha256 must match the actual input")
    doc = ezdxf.readfile(path)
    findings, skipped, dimensions, text_values = [], Counter(), [], []
    dimensions_by_handle = {}
    def flag(kind, scope, ent=None, **detail):
        findings.append({"kind": kind, "scope": scope, "handle": ent.dxf.handle if ent is not None else None, **detail})
    scopes = [(f"layout:{lay.name}", lay, False) for lay in doc.layouts]
    scopes += [(f"block:{b.name}", b, True) for b in doc.blocks if not b.name.upper().startswith(("*MODEL_SPACE", "*PAPER_SPACE"))]
    counts = []
    closed_layers = set(checks.get("closed_layers", []))
    clean = checks.get("clean_drawing", False)
    forbidden = checks.get("forbidden_layers", [])
    if not isinstance(clean, bool):
        raise ValueError("clean_drawing must be boolean")
    if not isinstance(forbidden, list) or any(not isinstance(s, str) or not s.strip() for s in forbidden):
        raise ValueError("forbidden_layers must be a list of nonempty layer names")
    names = {s.casefold() for s in forbidden}
    for layer in doc.layers:
        if layer.dxf.name.casefold() in names:
            flag("forbidden_layer", "file", layer, name=layer.dxf.name)
    if clean:
        media = {"IMAGE", "IMAGEDEF", "OLE2FRAME", "PDFUNDERLAY", "DWFUNDERLAY", "DGNUNDERLAY",
                 "PDFDEFINITION", "DWFDEFINITION", "DGNDEFINITION"}
        for entity in doc.entitydb.values():
            if not entity.is_alive:
                continue
            kind = entity.dxftype()
            if kind in media:
                flag("embedded_or_linked_media", "file", entity, entity_type=kind)
            elif kind == "BLOCK" and entity.dxf.flags & 12:
                flag("external_reference", "file", entity, name=entity.dxf.name)
    def q(value):
        value = float(value)
        if not math.isfinite(value):
            raise ValueError("nonfinite geometry")
        return round(value / tolerance)
    def qp(point):
        return tuple(q(v) for v in point)
    for scope, entities, in_block in scopes:
        counts.append({"scope": scope, "types": dict(Counter(e.dxftype() for e in entities))})
        if in_block and scope[6:].upper().startswith("*D"):
            skipped["anonymous_dimension_display_entities"] += len(entities)
            continue
        seen = {}
        for e in entities:
            typ, d = e.dxftype(), e.dxf
            if d.is_supported("color"):
                allowed = (0, 256) if in_block else (256,)
                if d.get("color", 256) not in allowed or d.hasattr("true_color"):
                    flag("color_override", scope, e, color=d.get("color", 256), true_color=d.get("true_color"))
                lt = d.get("linetype", "BYLAYER").upper()
                if lt not in (("BYLAYER", "BYBLOCK") if in_block else ("BYLAYER",)):
                    flag("linetype_override", scope, e, value=lt)
                lw = d.get("lineweight", -1)
                if lw not in ((-1, -2) if in_block else (-1,)):
                    flag("lineweight_override", scope, e, value=lw)
            if typ in ("TEXT", "MTEXT", "ATTRIB", "ATTDEF"):
                text_values.append(e.plain_text() if typ == "MTEXT" else d.get("text", ""))
            if typ == "INSERT":
                text_values.extend(a.dxf.text for a in e.attribs)
                if d.name not in doc.blocks:
                    flag("missing_block", scope, e, name=d.name)
                else:
                    skipped["insert_instance_transform_and_overlap"] += 1
                continue
            if typ in ("DIMENSION", "ARC_DIMENSION"):
                row = {"scope": scope, "handle": d.handle, "type": typ, "text": d.get("text", ""), "measurement": None, "unit": None}
                if row["text"] not in ("", "<>"):
                    flag("dimension_text_override", scope, e, text=row["text"])
                subtype = d.dimtype & 15
                if linear_associations and typ == "DIMENSION" and subtype in (0, 1) and scope == f"layout:{doc.modelspace().name}":
                    association = row["association"] = linear_association(e)
                    if association["status"] != "two_paths_resolved":
                        flag("linear_dimension_association_review", scope, e, reason=association["reason"])
                if typ == "DIMENSION" and subtype in (0, 1, 2, 3, 4, 5):
                    try:
                        value = float(e.get_measurement())
                        if not math.isfinite(value):
                            raise ValueError("nonfinite dimension")
                        row.update(measurement=value, unit="deg" if subtype in (2, 5) else "drawing_units")
                        factor = float(e.override().get("dimlfac", 1.0))
                        row["linear_scale_factor"] = factor
                        if not math.isfinite(factor) or factor != 1.0:
                            flag("dimension_scale_review", scope, e, value=str(factor))
                    except (ValueError, TypeError, AttributeError, ZeroDivisionError) as error:
                        row["error"] = str(error)
                        flag("dimension_measurement_unavailable", scope, e)
                else:
                    skipped[f"native_measurement_required:{typ}:{subtype}"] += 1
                dimensions.append(row)
                dimensions_by_handle[d.handle] = row
                continue
            key, lengths = None, []
            try:
                if typ == "LINE":
                    key = (typ, tuple(sorted((qp(d.start), qp(d.end)))))
                    lengths = [math.dist(d.start, d.end)]
                elif typ in ("CIRCLE", "ARC"):
                    radius = float(d.radius)
                    key = (typ, qp(d.center), q(radius), qp(d.extrusion))
                    sweep = 360.0 if typ == "CIRCLE" else (d.end_angle - d.start_angle) % 360.0
                    if typ == "ARC":
                        key += (round(d.start_angle % 360.0, 9), round(sweep, 9))
                    if radius <= 0:
                        flag("invalid_radius", scope, e, radius=radius)
                    lengths = [abs(radius) * math.radians(sweep)]
                elif typ == "LWPOLYLINE":
                    points = list(e.get_points("xyb"))
                    xy = [(float(v[0]), float(v[1])) for v in points]
                    for p in xy:
                        qp(p)
                    if len(xy) < 2:
                        flag("degenerate_polyline", scope, e)
                    if d.layer in closed_layers and not e.closed:
                        flag("unclosed_boundary", scope, e, layer=d.layer)
                    seq = list(zip(points, points[1:] + (points[:1] if e.closed else [])))
                    for a, b in seq:
                        chord = math.dist(a[:2], b[:2])
                        bulge = float(a[2])
                        if not math.isfinite(bulge):
                            raise ValueError("nonfinite bulge")
                        lengths.append(chord if not bulge else chord * (1 + bulge * bulge) / abs(bulge) * abs(math.atan(bulge)))
                    if any(p[2] for p in points):
                        if not curve_checks:
                            skipped["curved_polyline_self_intersection_and_duplicates"] += 1
                    elif len(seq) > max_poly_segments:
                        skipped["polyline_over_segment_budget"] += 1
                    else:
                        crossings = self_intersections(xy, e.closed, tolerance)
                        if crossings:
                            flag("polyline_self_intersection", scope, e, intersections=crossings)
                        verts = tuple(qp(p) for p in xy)
                        if verts:
                            if e.closed:
                                versions = [v[i:]+v[:i] for v in (verts, tuple(reversed(verts))) for i in range(len(v))]
                                canonical = min(versions)
                            else:
                                canonical = min(verts, tuple(reversed(verts)))
                            key = (typ, bool(e.closed), canonical, q(d.elevation), qp(d.extrusion))
                elif typ not in ("TEXT", "MTEXT", "ATTRIB", "ATTDEF", "POINT", "VIEWPORT"):
                    skipped[f"geometry:{typ}"] += 1
                for i, length in enumerate(lengths):
                    if not math.isfinite(length):
                        raise ValueError("nonfinite segment length")
                    if length <= tolerance:
                        flag("zero_length", scope, e, segment=i, length=length)
                    elif length < short_threshold:
                        flag("short_segment_candidate", scope, e, segment=i, length=length)
                if key is not None:
                    key = (d.layer, key)
                    if key in seen:
                        flag("duplicate_geometry_candidate", scope, e, other_handle=seen[key], layer=d.layer)
                    else:
                        seen[key] = d.handle
            except (ValueError, TypeError, AttributeError, OverflowError) as error:
                flag("geometry_inspection_error", scope, e, error=str(error))
    # Traverse definitions, not flattened display entities: bounded cycle detection.
    graph = {b.name: [e.dxf.name for e in b if e.dxftype() == "INSERT"] for b in doc.blocks}
    done, active = set(), set()
    def visit(name):
        if name in active:
            flag("cyclic_block_reference", f"block:{name}")
            return
        if name in done:
            return
        if len(active) >= 128:
            flag("block_depth_limit", f"block:{name}")
            return
        active.add(name)
        for child in graph.get(name, []):
            visit(child)
        active.remove(name)
        done.add(name)
    for name in graph:
        visit(name)
    if "expected_units" in checks and checks["expected_units"] != doc.units:
        flag("units_mismatch", "file", expected=checks["expected_units"], actual=doc.units)
    # Match the selected instance, not a class elsewhere in the same file or its display block.
    expectations = checks.get("reference_objects", [])
    if not isinstance(expectations, list):
        raise ValueError("reference_objects must be an array")
    for obj in expectations:
        if not isinstance(obj, dict) or not all(isinstance(obj.get(k), str) and obj[k].strip()
                                               for k in ("handle", "type", "source_id")):
            raise ValueError("each reference object needs handle, type and source_id")
        entity = doc.entitydb.get(obj["handle"].upper())
        actual = entity.dxftype() if entity is not None and entity.is_alive else None
        if actual != obj["type"].upper():
            flag("reference_object_type_mismatch", "file", expected_handle=obj["handle"],
                 source_id=obj["source_id"], expected=obj["type"], actual=actual)
    for value in checks.get("identity_texts", []):
        if not isinstance(value, str) or not value.strip():
            raise ValueError("identity_texts must contain nonempty strings")
        if not any(value in text for text in text_values):
            flag("identity_text_missing", "file", expected=value)
    checked = set()
    for expectation in checks.get("dimensions", []):
        handle = expectation["handle"]
        if handle in checked:
            raise ValueError("duplicate dimension expectation")
        checked.add(handle)
        limit = positive(expectation["tolerance"], "dimension tolerance")
        expected = expectation["value"]
        if isinstance(expected, bool) or not isinstance(expected, (int, float)) or not math.isfinite(expected):
            raise ValueError("dimension expected value must be finite")
        if not expectation.get("source_id"):
            raise ValueError("dimension expectation requires source_id")
        row = dimensions_by_handle.get(handle)
        if row is None or row["measurement"] is None:
            flag("dimension_expected_measurement_unavailable", "file", expected_handle=handle)
        elif row["unit"] != expectation["unit"]:
            flag("dimension_unit_mismatch", row["scope"], expected_handle=handle)
        elif abs(row["measurement"] - expected) > limit:
            flag("dimension_mismatch", row["scope"], expected_handle=handle, expected=expected, actual=row["measurement"], tolerance=limit)
    curves = None
    if curve_checks:
        from site_curve_audit import audit_curves
        curves = audit_curves(doc, tolerance=tolerance, max_primitives=curve_max_primitives,
                              max_pairs=curve_max_pairs, max_findings=curve_max_findings)
        findings.extend(curves["findings"])
        skipped.update({f"curve_checks:{k}": v for k, v in curves["skipped_checks"].items()})
    # ezdxf audit can repair its in-memory document. It is intentionally never saved.
    structural = doc.audit()
    if structural.errors or structural.fixes:
        flag("dxf_audit_findings", "file", errors=len(structural.errors), in_memory_fixes=len(structural.fixes))
    after = sha256(path)
    if before != after:
        raise ValueError("input changed during read; discard this report and resolve writer ownership")
    report = {
        "schema_version": 1, "path": str(path), "sha256": before, "bytes": path.stat().st_size,
        "dxf_version": doc.dxfversion, "units": doc.units, "ezdxf_version": ezdxf.__version__,
        "tolerance": tolerance, "short_threshold": short_threshold, "scopes": counts,
        "layers": [{"name": l.dxf.name, "color": l.dxf.color, "linetype": l.dxf.linetype, "lineweight": l.dxf.lineweight, "locked": l.is_locked()} for l in doc.layers],
        "findings": findings, "finding_counts": dict(Counter(f["kind"] for f in findings)),
        "dimensions": dimensions, "dimension_expectations_checked": len(checked),
        "skipped_checks": dict(skipped), "input_unchanged": True,
        "status": "review_required" if findings or skipped else "no_findings_in_supported_checks",
        "native_acceptance": "not_performed", "source_coverage": "not_verified",
        "limits": ["Duplicates use quantized same-scope same-layer keys; partial overlap and bucket-boundary near-duplicates require separate checks.", "Block definitions are inspected, not transformed instances; anonymous dimension display geometry is excluded.", "Self-intersection is limited to straight LWPOLYLINE within the segment budget; HATCH, bulges, splines and other reported types need separate inspection.", "Closed flag and entity counts do not prove semantic boundaries, aperture clearance or complete source coverage."],
    }
    if curves is not None:
        report["curve_checks"] = curves
        report["limits"] = [
            "Ordinary duplicate keys remain quantized and same-layer. Optional analytic curve candidates are separately listed.",
            "Optional curve checks support horizontal coplanar LINE/ARC/CIRCLE/LWPOLYLINE within explicit budgets, with skips reported.",
            "Block definitions are inspected, not transformed instances. Source semantics, coverage and native acceptance remain unverified.",
            "Shared endpoints and tangent contacts are counted. Intersections and overlaps are review candidates, including across layers.",
        ]
    if linear_associations:
        items = [row["association"] for row in dimensions if "association" in row]
        resolved = sum(item["status"] == "two_paths_resolved" for item in items)
        report["linear_associations"] = {"scope": "model_space_linear_and_aligned", "checked": len(items),
                                         "two_paths_resolved": resolved, "review_required": len(items) - resolved}
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dxf", type=Path)
    parser.add_argument("--checks", type=Path)
    parser.add_argument("--tolerance", type=float, default=1e-6)
    parser.add_argument("--short-threshold", type=float, default=1.0)
    parser.add_argument("--linear-associations", action="store_true",
                        help="check both geometry reference paths of model-space linear/aligned dimensions")
    parser.add_argument("--curve-checks", action="store_true",
                        help="add bounded analytic overlap/intersection candidates for horizontal coplanar 2D geometry")
    parser.add_argument("--curve-max-primitives", type=int, default=20000)
    parser.add_argument("--curve-max-pairs", type=int, default=200000)
    parser.add_argument("--curve-max-findings", type=int, default=2000)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    try:
        checks = json.loads(args.checks.read_text(encoding="utf-8-sig")) if args.checks else None
        report = audit(args.dxf, tolerance=args.tolerance, short_threshold=args.short_threshold,
                       checks=checks, linear_associations=args.linear_associations, curve_checks=args.curve_checks,
                       curve_max_primitives=args.curve_max_primitives, curve_max_pairs=args.curve_max_pairs,
                       curve_max_findings=args.curve_max_findings)
        if args.out:
            write_json_new(args.out, report)
        print(json.dumps(report, ensure_ascii=False, allow_nan=False))
        return 1 if report["status"] == "review_required" else 0
    except (ValueError, KeyError, TypeError, OSError, ezdxf.DXFError) as error:
        print(json.dumps({"error": str(error)}, ensure_ascii=False))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
