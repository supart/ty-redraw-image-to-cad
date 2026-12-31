#!/usr/bin/env python3
"""Bounded analytic candidates for horizontal, coplanar DXF line and circle geometry."""
from __future__ import annotations

from collections import Counter
import math

TAU = math.tau


def _sub(a, b):
    return a[0] - b[0], a[1] - b[1]


def _dot(a, b):
    return a[0] * b[0] + a[1] * b[1]


def _cross(a, b):
    return a[0] * b[1] - a[1] * b[0]


def _point(center, radius, angle):
    return center[0] + radius * math.cos(angle), center[1] + radius * math.sin(angle)


def _intervals(p):
    if p["sweep"] >= TAU - 1e-12:
        return [(0.0, TAU)]
    start = p["start"] % TAU
    end = start + p["sweep"]
    return [(start, end)] if end <= TAU else [(start, TAU), (0.0, end - TAU)]


def _on_arc(p, point, tol):
    if abs(math.dist(point, p["center"]) - p["radius"]) > tol * 2:
        return False
    angle = math.atan2(point[1] - p["center"][1], point[0] - p["center"][0])
    delta = (angle - p["start"]) % TAU
    eps = tol / p["radius"]
    return p["sweep"] >= TAU - 1e-12 or delta <= p["sweep"] + eps or TAU - delta <= eps


def _endpoint(p, point, tol):
    return not p.get("full", False) and (
        math.dist(point, p["a"]) <= tol * 2 or math.dist(point, p["b"]) <= tol * 2
    )


def _bbox(p):
    points = [p["a"], p["b"]]
    if p["kind"] == "arc":
        for angle in (0, math.pi / 2, math.pi, 3 * math.pi / 2):
            point = _point(p["center"], p["radius"], angle)
            if p["full"] or (angle - p["start"]) % TAU <= p["sweep"] + 1e-12:
                points.append(point)
    return min(x for x, _ in points), min(y for _, y in points), max(x for x, _ in points), max(y for _, y in points)


def _line(a, b, base, tol):
    if math.dist(a, b) <= tol:
        raise ValueError("degenerate_segment")
    return {**base, "kind": "line", "a": a, "b": b}


def _arc(center, radius, start, sweep, base, tol):
    if not all(math.isfinite(v) for v in (*center, radius, start, sweep)):
        raise ValueError("nonfinite_geometry")
    if radius <= tol or sweep <= 0 or sweep > TAU + 1e-10:
        raise ValueError("degenerate_arc")
    p = {**base, "kind": "arc", "center": center, "radius": radius, "start": start % TAU,
         "sweep": min(sweep, TAU), "full": sweep >= TAU - 1e-12}
    p["a"] = _point(center, radius, start)
    p["b"] = _point(center, radius, start + sweep)
    return p


def _primitives(e, scope, tol):
    """OCS is converted to WCS. Oblique planes are explicitly unsupported."""
    typ, d = e.dxftype(), e.dxf
    base = {"scope": scope, "handle": d.handle, "layer": d.layer, "entity_type": typ}
    if typ == "LINE":
        a, b = tuple(d.start), tuple(d.end)
        if not all(math.isfinite(v) for v in (*a, *b)):
            raise ValueError("nonfinite_geometry")
        if abs(a[2] - b[2]) > tol:
            raise ValueError("nonhorizontal_plane")
        return [_line(a[:2], b[:2], {**base, "segment": 0, "z": a[2]}, tol)]
    normal = tuple(d.extrusion)
    if not all(math.isfinite(v) for v in normal):
        raise ValueError("nonfinite_geometry")
    length = math.sqrt(sum(v * v for v in normal))
    if length == 0 or math.hypot(normal[0], normal[1]) > 1e-12 * length:
        raise ValueError("oblique_or_invalid_ocs")
    ocs, sign = e.ocs(), 1 if normal[2] > 0 else -1
    if typ in ("ARC", "CIRCLE"):
        center3 = tuple(ocs.to_wcs(d.center))
        radius = float(d.radius)
        if not all(math.isfinite(v) for v in (*center3, radius)):
            raise ValueError("nonfinite_geometry")
        if typ == "CIRCLE":
            start, sweep = 0.0, TAU
        else:
            sa, ea = float(d.start_angle), float(d.end_angle)
            if not math.isfinite(sa + ea):
                raise ValueError("nonfinite_geometry")
            sweep = math.radians((ea - sa) % 360)
            # A negative Z OCS reverses the world-space orientation.
            angle = math.radians(sa if sign > 0 else ea)
            local = (d.center.x + radius * math.cos(angle), d.center.y + radius * math.sin(angle), d.center.z)
            w = ocs.to_wcs(local)
            start = math.atan2(w.y - center3[1], w.x - center3[0])
        return [_arc(center3[:2], radius, start, sweep, {**base, "segment": 0, "z": center3[2]}, tol)]
    points = list(e.get_points("xyb"))
    if len(points) < 2:
        raise ValueError("degenerate_polyline")
    for point in points:
        if not all(math.isfinite(float(v)) for v in point):
            raise ValueError("nonfinite_geometry")
    result = []
    sequence = list(zip(points, points[1:] + (points[:1] if e.closed else [])))
    for index, (a, b) in enumerate(sequence):
        wa, wb = ocs.to_wcs((a[0], a[1], d.elevation)), ocs.to_wcs((b[0], b[1], d.elevation))
        if not all(math.isfinite(v) for v in (*wa, *wb)):
            raise ValueError("nonfinite_geometry")
        aa, bb = (wa.x, wa.y), (wb.x, wb.y)
        item = {**base, "segment": index, "z": wa.z}
        bulge = float(a[2]) * sign
        if not bulge:
            result.append(_line(aa, bb, item, tol))
            continue
        chord = math.dist(aa, bb)
        if chord <= tol:
            raise ValueError("degenerate_segment")
        delta = _sub(bb, aa)
        offset = chord * (1 - bulge * bulge) / (4 * bulge)
        center = ((aa[0] + bb[0]) / 2 - delta[1] * offset / chord,
                  (aa[1] + bb[1]) / 2 + delta[0] * offset / chord)
        radius = chord * (1 + bulge * bulge) / (4 * abs(bulge))
        begin = aa if bulge > 0 else bb
        start = math.atan2(begin[1] - center[1], begin[0] - center[0])
        result.append(_arc(center, radius, start, abs(4 * math.atan(bulge)), item, tol))
    return result


def _relations(a, b, tol):
    """Return positive-length overlap or isolated intersections, with tangent flags."""
    if a["kind"] == b["kind"] == "line":
        u, v, w = _sub(a["b"], a["a"]), _sub(b["b"], b["a"]), _sub(b["a"], a["a"])
        length = math.hypot(*u)
        det = _cross(u, v)
        if abs(_cross(u, w)) / length <= tol and abs(_cross(u, _sub(b["b"], a["a"]))) / length <= tol:
            axis = (u[0] / length, u[1] / length)
            first, last = sorted((_dot(w, axis), _dot(_sub(b["b"], a["a"]), axis)))
            overlap = min(length, last) - max(0, first)
            if overlap > tol:
                return overlap, []
            if overlap >= -tol:
                distance = max(0, min(length, (max(0, first) + min(length, last)) / 2))
                return 0, [((a["a"][0] + axis[0] * distance, a["a"][1] + axis[1] * distance), False)]
            return 0, []
        if abs(det) <= 1e-15 * length * math.hypot(*v):
            return 0, []
        t, s = _cross(w, v) / det, _cross(w, u) / det
        if -tol / length <= t <= 1 + tol / length and -tol / math.hypot(*v) <= s <= 1 + tol / math.hypot(*v):
            return 0, [((a["a"][0] + t * u[0], a["a"][1] + t * u[1]), False)]
        return 0, []
    if a["kind"] == b["kind"] == "arc":
        c, r, other, radius = a["center"], a["radius"], b["center"], b["radius"]
        distance = math.dist(c, other)
        if distance <= tol and abs(r - radius) <= tol:
            angular = sum(max(0.0, min(hi, end) - max(lo, start))
                          for lo, hi in _intervals(a) for start, end in _intervals(b))
            if angular * min(r, radius) > tol:
                return angular * min(r, radius), []
            points = [(p, False) for p in (a["a"], a["b"], b["a"], b["b"])
                      if _on_arc(a, p, tol) and _on_arc(b, p, tol)]
            return 0, points
        if distance <= tol or distance > r + radius + tol or distance < abs(r - radius) - tol:
            return 0, []
        along = (r * r - radius * radius + distance * distance) / (2 * distance)
        height2 = r * r - along * along
        if height2 < -tol * max(r, radius) * 2:
            return 0, []
        tangent = abs(distance - (r + radius)) <= tol or abs(distance - abs(r - radius)) <= tol
        height = math.sqrt(max(0.0, height2))
        axis = ((other[0] - c[0]) / distance, (other[1] - c[1]) / distance)
        foot = (c[0] + along * axis[0], c[1] + along * axis[1])
        points = [(foot[0] - axis[1] * height, foot[1] + axis[0] * height)]
        if not tangent:
            points.append((foot[0] + axis[1] * height, foot[1] - axis[0] * height))
        return 0, [(p, tangent) for p in points if _on_arc(a, p, tol) and _on_arc(b, p, tol)]
    line, arc = (a, b) if a["kind"] == "line" else (b, a)
    vector = _sub(line["b"], line["a"])
    length = math.hypot(*vector)
    axis = vector[0] / length, vector[1] / length
    projected = _dot(_sub(arc["center"], line["a"]), axis)
    foot = (line["a"][0] + projected * axis[0], line["a"][1] + projected * axis[1])
    distance = math.dist(foot, arc["center"])
    if distance > arc["radius"] + tol:
        return 0, []
    tangent = abs(distance - arc["radius"]) <= tol
    offset = math.sqrt(max(0.0, arc["radius"] ** 2 - distance ** 2))
    distances = [projected] if tangent else [projected - offset, projected + offset]
    points = [(line["a"][0] + axis[0] * s, line["a"][1] + axis[1] * s)
              for s in distances if -tol <= s <= length + tol]
    return 0, [(p, tangent) for p in points if _on_arc(arc, p, tol)]


def audit_curves(doc, *, tolerance=1e-6, max_primitives=20000, max_pairs=200000, max_findings=2000):
    """Read a loaded ezdxf document without changes and return bounded candidates."""
    if not math.isfinite(tolerance) or tolerance <= 0:
        raise ValueError("curve tolerance must be finite and positive")
    for value in (max_primitives, max_pairs, max_findings):
        if not isinstance(value, int) or isinstance(value, bool) or value < 1:
            raise ValueError("curve budgets must be positive integers")
    scopes = [(f"layout:{lay.name}", lay) for lay in doc.layouts]
    scopes += [(f"block:{b.name}", b) for b in doc.blocks
               if not b.name.upper().startswith(("*MODEL_SPACE", "*PAPER_SPACE", "*D"))]
    findings, skipped, contacts = [], Counter(), Counter()
    groups, primitive_count, pair_tests = {}, 0, 0
    supported = {"LINE", "ARC", "CIRCLE", "LWPOLYLINE"}
    primitive_budget_reached = False
    for scope, entities in scopes:
        for e in entities:
            typ = e.dxftype()
            if typ not in supported:
                if typ in ("INSERT", "SPLINE", "ELLIPSE", "POLYLINE", "3DFACE", "SOLID", "REGION", "HATCH"):
                    skipped[f"unsupported_entity:{typ}"] += 1
                continue
            if primitive_budget_reached:
                skipped["entities_after_primitive_budget"] += 1
                continue
            # Avoid materializing an unbounded list for a single polyline.
            count = max(0, len(e) - (0 if e.closed else 1)) if typ == "LWPOLYLINE" else 1
            if primitive_count + count > max_primitives:
                primitive_budget_reached = True
                skipped["primitive_budget_exhausted"] += 1
                skipped["entities_after_primitive_budget"] += 1
                continue
            try:
                primitives = _primitives(e, scope, tolerance)
                for primitive in primitives:
                    primitive["bbox"] = _bbox(primitive)
                groups.setdefault(scope, []).extend(primitives)
                primitive_count += len(primitives)
            except (ValueError, TypeError, AttributeError, OverflowError, ZeroDivisionError) as error:
                skipped[f"entity_not_checked:{error}"] += 1
    stop = False
    for scope, primitives in groups.items():
        ordered = sorted(primitives, key=lambda p: p["bbox"][0])
        for index, a in enumerate(ordered):
            if stop:
                break
            for other_index in range(index + 1, len(ordered)):
                b = ordered[other_index]
                if b["bbox"][0] > a["bbox"][2] + tolerance:
                    break
                if pair_tests >= max_pairs:
                    skipped["pair_budget_exhausted"] += 1
                    stop = True
                    break
                pair_tests += 1
                if abs(a["z"] - b["z"]) > tolerance or b["bbox"][1] > a["bbox"][3] + tolerance or a["bbox"][1] > b["bbox"][3] + tolerance:
                    continue
                overlap, points = _relations(a, b, tolerance)
                details = {"scope": scope, "handle": a["handle"], "segment": a["segment"],
                           "layer": a["layer"], "other_handle": b["handle"], "other_segment": b["segment"],
                           "other_layer": b["layer"], "same_entity": a["handle"] == b["handle"]}
                candidates = []
                if overlap > tolerance:
                    candidates.append({"kind": "curve_overlap_candidate", "overlap_length": overlap, **details})
                unique = []
                for point, tangent in points:
                    if any(math.dist(point, prior) <= tolerance for prior in unique):
                        continue
                    unique.append(point)
                    if tangent:
                        contacts["tangent_contacts"] += 1
                    elif _endpoint(a, point, tolerance) and _endpoint(b, point, tolerance):
                        contacts["shared_endpoint_contacts"] += 1
                    else:
                        candidates.append({"kind": "curve_intersection_candidate", "point": list(point),
                                           "contact": "junction" if _endpoint(a, point, tolerance) or _endpoint(b, point, tolerance) else "crossing", **details})
                room = max_findings - len(findings)
                findings.extend(candidates[:room])
                if len(candidates) > room or len(findings) >= max_findings:
                    skipped["finding_budget_exhausted"] += 1
                    stop = True
                    break
        if stop:
            break
    return {"schema_version": 1, "mode": "analytic_horizontal_coplanar", "tolerance": tolerance,
            "budgets": {"max_primitives": max_primitives, "max_pairs": max_pairs, "max_findings": max_findings},
            "primitives_checked": primitive_count, "pair_tests": pair_tests, "contacts": dict(contacts),
            "findings": findings, "finding_counts": dict(Counter(f["kind"] for f in findings)),
            "skipped_checks": dict(skipped),
            "status": "review_required" if findings or skipped else "no_findings_in_supported_checks",
            "native_acceptance": "not_performed", "source_coverage": "not_verified",
            "limits": ["Candidates include cross-layer intersections within one container and horizontal plane.",
                       "Block definitions are inspected separately. INSERT instances, oblique planes and other listed entities are not expanded.",
                       "Tolerance is in drawing units. Widths, source semantics and engineering accuracy are not assessed.",
                       "Shared endpoints and tangent contacts are counted without becoming overlap findings."]}
