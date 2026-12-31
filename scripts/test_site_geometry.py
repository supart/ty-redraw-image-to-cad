#!/usr/bin/env python3
"""Offline synthetic tests for explicit site-plan geometry generation."""
from __future__ import annotations

import copy
import hashlib
import json
import math
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import ezdxf
from ezdxf.math import bulge_to_arc

from calibrate import calibrate
from site_plan_geometry import APPID, SimilarityTransform, build_document, fillet_vertices, generate


def example(down=False):
    return {"schema_version": 1, "unit": "mm", "source_y_down": down,
            "transform": {"a": 2., "b": 0., "dx": 100., "dy": -40.},
            "calibration_status": "unverified",
            "paths": [{"id": "road-a", "layer": "ROAD_OUT", "closed": False,
                       "points": [[0, 0], [20, 0, 3], [20, 20]], "source_crop": [0, 0, 30, 30]}]}


class SiteGeometryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="ty_site_geometry_test_")
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def write_input(self, data, name="geometry.json"):
        path = self.root/name
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        return path

    def test_transform_matches_calibration_and_inverse(self):
        angle, scale = math.radians(17), 3.5
        a, b = scale*math.cos(angle), scale*math.sin(angle)

        def control(ident, x, y):
            return {"id": ident, "source": [x, y], "target": [a*x+b*y+120, b*x-a*y-70]}

        controls = {"schema_version": 1, "unit": "mm", "source_y_down": True, "max_residual": .001,
                    "fit": [control("f1", 0, 0), control("f2", 100, 0), control("f3", 0, 100)],
                    "check": [control("c1", 30, 70)]}
        result = calibrate(controls)
        transform = SimilarityTransform.from_data(result)
        self.assertEqual(result["status"], "within_requested_residual")
        self.assertAlmostEqual(transform.scale, scale)
        for point in ((3, 8), (-20, 12), (0, 0)):
            target = transform.forward(point)
            self.assertAlmostEqual(target[0], a*point[0]+b*point[1]+120)
            self.assertAlmostEqual(target[1], b*point[0]-a*point[1]-70)
            back = transform.inverse(target)
            self.assertAlmostEqual(back[0], point[0])
            self.assertAlmostEqual(back[1], point[1])

    def test_transform_rejects_invalid_values(self):
        for change in ({"a": 0, "b": 0}, {"a": True}, {"a": float("inf")}, {"dx": float("nan")}):
            data = example()
            data["transform"].update(change)
            with self.assertRaises(ValueError):
                SimilarityTransform.from_data(data)
        data = example()
        data["source_y_down"] = 1
        with self.assertRaises(ValueError):
            SimilarityTransform.from_data(data)

    def test_left_right_and_y_reflection_have_correct_arcs(self):
        for down in (False, True):
            for turn in (-1, 1):
                data = example(down)
                data["transform"].update(a=0, b=2)  # rotation must preserve bulge orientation
                data["paths"][0]["points"][-1][1] *= turn
                doc, index = build_document(data)
                values = list(doc.modelspace())[0].get_points("xyb")
                self.assertEqual(len(values), 4)
                self.assertEqual(math.copysign(1, values[1][2]), (-1 if down else 1)*turn)
                center, _, _, radius = bulge_to_arc(values[1][:2], values[2][:2], values[1][2])
                self.assertAlmostEqual(radius, 6)
                # The circle center lies 3 source units from either tangent point.
                expected_center = SimilarityTransform.from_data(data).forward((17, 3*turn))
                self.assertAlmostEqual(center.x, expected_center[0])
                self.assertAlmostEqual(center.y, expected_center[1])
                self.assertEqual(index["objects"][0]["points"], data["paths"][0]["points"])

    def test_closed_rounded_corner_spans_first_and_last_edges(self):
        data = example(True)
        data["paths"][0].update(closed=True, points=[[0, 0, 2], [20, 0], [20, 20], [0, 20], [0, 0]])
        doc, index = build_document(data)
        path = list(doc.modelspace())[0]
        self.assertTrue(path.closed)
        self.assertEqual(len(path), 5)
        self.assertEqual(len(index["objects"][0]["normalized_points"]), 4)
        p = path.get_points("xyb")
        self.assertAlmostEqual(p[0][2], -math.tan(math.pi/8))
        self.assertNotEqual(p[0][:2], p[-1][:2])

    def test_open_explicit_repeat_and_adjacent_repeat_rejected(self):
        invalid = [
            [[0, 0], [20, 0], [0, 0]],
            [[0, 0], [0, 0], [20, 0]],
            [[0, 0, 1], [20, 0]],
            [[0, 0], [20, 0, 1]],
        ]
        for points in invalid:
            with self.subTest(points=points):
                data = example()
                data["paths"][0]["points"] = points
                with self.assertRaises(ValueError):
                    build_document(data)

    def test_oversized_corner_and_competing_fillets_rejected(self):
        invalid = [
            [[0, 0], [10, 0, 11], [10, 20]],
            [[0, 0], [10, 0, 6], [10, 10, 6], [20, 10]],
        ]
        for points in invalid:
            data = example()
            data["paths"][0]["points"] = points
            with self.assertRaisesRegex(ValueError, "exceed edge"):
                build_document(data)

    def test_fillet_tangent_point_shared_by_two_arcs(self):
        data = example()
        data["paths"][0]["points"] = [[0, 0], [10, 0, 5], [10, 10, 5], [20, 10]]
        doc, _ = build_document(data)
        points = list(doc.modelspace())[0].get_points("xyb")
        self.assertEqual(len(points), 5)
        self.assertEqual(sum(bool(p[2]) for p in points), 2)
        self.assertTrue(all(math.dist(a[:2], b[:2]) > 0 for a, b in zip(points, points[1:])))

    def test_near_straight_and_reversing_fillets_rejected(self):
        for end in ([20, 0], [0, 0.00000001]):
            data = example()
            data["paths"][0]["points"] = [[0, 0], [10, 0, 1], end]
            with self.assertRaisesRegex(ValueError, "nondegenerate"):
                build_document(data)

    def test_large_offsets_preserve_short_edges_and_precision_loss_rejected(self):
        data = example()
        data["paths"][0]["points"] = [[1e12, 0], [1e12+.25, 0], [1e12+.25, .25]]
        doc, _ = build_document(data)
        self.assertEqual(len(list(doc.modelspace())[0]), 3)
        data = example()
        data["transform"].update(a=1e-320, b=0)
        data["paths"][0]["points"] = [[0, 0], [1, 0]]
        with self.assertRaisesRegex(ValueError, "coordinate resolution"):
            build_document(data)
        data = example()
        data["paths"][0]["points"] = [[1e12-10, 1e12], [1e12, 1e12, 1e-20], [1e12, 1e12+10]]
        with self.assertRaisesRegex(ValueError, "source coordinate resolution"):
            build_document(data)

    def test_closure_radius_conflict_and_bad_types_rejected(self):
        data = example()
        data["paths"][0].update(closed=True, points=[[0, 0, 1], [20, 0], [20, 20], [0, 0, 2]])
        with self.assertRaises(ValueError):
            build_document(data)
        for field, value in (("schema_version", True), ("unit", "m"), ("calibration_status", "passed")):
            data = example()
            data[field] = value
            with self.assertRaises(ValueError):
                build_document(data)
        for bad_point in ([0, True], [0, float("inf")], [0, 0, -1]):
            data = example()
            data["paths"][0]["points"][1] = bad_point
            with self.assertRaises(ValueError):
                build_document(data)

    def test_open_occlusion_gap_remains_open(self):
        data = example()
        data["paths"] = [
            {"id": "visible-1", "layer": "ROAD_OUT", "closed": False, "points": [[0, 0], [10, 0]]},
            {"id": "visible-2", "layer": "ROAD_OUT", "closed": False, "points": [[14, 0], [20, 0]]},
        ]
        doc, _ = build_document(data)
        paths = list(doc.modelspace())
        self.assertEqual(len(paths), 2)
        self.assertTrue(all(not p.closed for p in paths))
        self.assertEqual(paths[0].get_points("xy")[-1], (120, -40))
        self.assertEqual(paths[1].get_points("xy")[0], (128, -40))

    def test_serialize_hashes_stable_ids_editable_text_and_circles(self):
        data = example(True)
        data["texts"] = [{"id": "建筑文字", "layer": "TEXT", "text": "楼名待核", "position": [4, 8],
                          "height": 2, "rotation": 30}]
        data["circles"] = [{"id": "tree-1", "layer": "TREE", "center": [8, 4], "radius": 2}]
        source = self.root/"源图.bin"
        source.write_bytes(b"synthetic source bytes")
        data["source_image"] = source.name
        data["source_image_sha256"] = hashlib.sha256(source.read_bytes()).hexdigest()
        input_path = self.write_input(data, "中文输入.json")
        output = self.root/"总平面.dxf"
        index = generate(input_path, output)
        reread = ezdxf.readfile(output)
        self.assertEqual(reread.dxfversion, "AC1032")
        self.assertEqual(reread.units, 4)
        self.assertEqual(index["input_sha256"], hashlib.sha256(input_path.read_bytes()).hexdigest())
        self.assertEqual(index["dxf_sha256"], hashlib.sha256(output.read_bytes()).hexdigest())
        self.assertEqual(index["source_image_hash_verification"], "verified")
        self.assertEqual(index["effective_calibration_status"], "unverified")
        self.assertEqual({e.get_xdata(APPID)[0].value for e in reread.modelspace()}, {"road-a", "tree-1", "建筑文字"})
        self.assertEqual(next(e for e in reread.modelspace() if e.dxftype() == "TEXT").dxf.text, "楼名待核")
        self.assertEqual({e.dxftype() for e in reread.modelspace()}, {"LWPOLYLINE", "CIRCLE", "TEXT"})
        self.assertTrue((self.root/"总平面_sources.json").exists())

    def test_without_source_or_with_declared_checked_no_calibration_claim(self):
        data = example()
        data["calibration_status"] = "checked"
        index = generate(self.write_input(data), self.root/"out.dxf")
        self.assertTrue(index["geometry_only"])
        self.assertEqual(index["calibration_status"], "checked")
        self.assertEqual(index["effective_calibration_status"], "unverified")
        self.assertEqual(index["calibration_verification"], "not_performed_by_geometry_tool")
        self.assertIsNone(index["source_image_sha256"])

    def test_bad_image_hash_or_geometry_leaves_no_outputs(self):
        data = example()
        source = self.root/"source.bin"
        source.write_bytes(b"source")
        data.update(source_image=source.name, source_image_sha256="0"*64)
        with self.assertRaises(ValueError):
            generate(self.write_input(data), self.root/"bad.dxf")
        self.assertFalse((self.root/"bad.dxf").exists())
        self.assertFalse((self.root/"bad_sources.json").exists())
        data = example()
        data["paths"][0]["points"][1][2] = 300
        with self.assertRaises(ValueError):
            generate(self.write_input(data), self.root/"bad.dxf")
        self.assertFalse((self.root/"bad.dxf").exists())

    def test_no_overwrite_and_failed_second_publish_rolls_back_first(self):
        input_path = self.write_input(example())
        output, index_path = self.root/"out.dxf", self.root/"index.json"
        index_path.write_bytes(b"existing")
        with self.assertRaises(FileExistsError):
            generate(input_path, output, index_path)
        self.assertEqual(index_path.read_bytes(), b"existing")
        self.assertFalse(output.exists())
        index_path.unlink()
        original_open = Path.open

        def fail_second(path, mode="r", *args, **kwargs):
            if path == index_path and mode == "xb":
                raise OSError("synthetic second publish failure")
            return original_open(path, mode, *args, **kwargs)

        with patch.object(Path, "open", fail_second):
            with self.assertRaisesRegex(OSError, "synthetic"):
                generate(input_path, output, index_path)
        self.assertFalse(output.exists())
        self.assertFalse(index_path.exists())

    def test_cli_succeeds_and_refuses_overwrite(self):
        input_path = self.write_input(example(), "CLI中文.json")
        command = [sys.executable, str(Path(__file__).with_name("site_plan_geometry.py")),
                   str(input_path), "--out", str(self.root/"cli.dxf")]
        first = subprocess.run(command, capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(first.returncode, 0, first.stdout+first.stderr)
        self.assertEqual(json.loads(first.stdout)["status"], "geometry_generated_review_required")
        before = (self.root/"cli.dxf").read_bytes()
        second = subprocess.run(command, capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(second.returncode, 2)
        self.assertEqual(before, (self.root/"cli.dxf").read_bytes())


if __name__ == "__main__":
    unittest.main(verbosity=2)
