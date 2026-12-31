#!/usr/bin/env python3
"""Synthetic readback-review regression. No real drawings, CAD, or network."""
from __future__ import annotations

import argparse
import copy
import json
import math
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import ezdxf
from PIL import Image, ImageDraw
from pypdf import PdfReader

from calibrate import write_json_new
from site_plan_geometry import SimilarityTransform
from site_plan_review import nearest, primitives, review, sample_distance, sha256

WORK = None


class ReviewTest(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp(prefix=self._testMethodName + "_", dir=WORK))
        source = self.folder / "source.png"
        image = Image.new("RGB", (200, 180), "white")
        ImageDraw.Draw(image).line((20, 40, 180, 40), fill="black", width=2)
        image.save(source)
        doc = ezdxf.new("R2018", setup=True)
        doc.units = 4
        doc.layers.new("ROAD")
        m = doc.modelspace()
        self.road = m.add_line((20, -40), (180, -40), dxfattribs={"layer": "ROAD"})
        self.neighbour = m.add_line((20, -42), (180, -42), dxfattribs={"layer": "ROAD"})
        self.text = m.add_text("道路 A", dxfattribs={"height": 8, "rotation": 30, "insert": (65, -70)})
        self.arc = m.add_lwpolyline([(30, -100, math.tan(math.pi / 8)), (70, -100, 0)], format="xyb")
        dxf = self.folder / "readback.dxf"
        doc.saveas(dxf)
        self.config = {
            "schema_version": 1, "source": {"path": str(source), "sha256": sha256(source)},
            "readback": {"path": str(dxf), "sha256": sha256(dxf)},
            "source_y_down": True, "transform": {"a": 1, "b": 0, "dx": 0, "dy": 0},
            "calibration_status": "unverified",
            "evidence": [{"id": "west", "handle": self.road.dxf.handle, "type": "LINE", "layer": "ROAD",
                          "construction_points": [[20, 40], [180, 40]]}],
            "samples": [{"id": "h1", "evidence_id": "west", "kind": "holdout", "source": [80, 42]}],
            "coverage": [{"id": "north", "box": [10, 20, 190, 100],
                          "source_to_cad": "checked", "cad_to_source": "pending"}],
            "issues": [{"id": "Q1", "source": [140, 70], "reason": "A synthetic occlusion"}],
        }

    def run_review(self, config=None, name="output"):
        path = self.folder / (name + ".json")
        write_json_new(path, config or self.config)
        return review(path, self.folder / name)

    def test_bound_entity_prevents_neighbour_match(self):
        report = self.run_review()
        self.assertAlmostEqual(report["samples"][0]["distance_px"], 2)
        self.assertEqual(report["statistics"]["holdout"]["count"], 1)
        self.assertEqual(report["statistics"]["construction"]["count"], 0)
        self.assertEqual(report["source_coverage"], "not_verified")
        self.assertEqual(report["native_acceptance"], "not_performed")
        self.assertEqual(report["coverage"][0]["cad_to_source"], "pending")
        self.assertTrue(report["input_unchanged"])
        self.assertEqual(len(PdfReader(self.folder / "output" / "overlay.pdf").pages), 1)
        self.assertEqual(len(PdfReader(self.folder / "output" / "details.pdf").pages), 1)
        self.assertTrue((self.folder / "output" / "crops" / "00001.png").exists())

    def test_readback_hash_mismatch_before_output(self):
        data = copy.deepcopy(self.config)
        data["readback"]["sha256"] = "0" * 64
        with self.assertRaisesRegex(ValueError, "SHA256"):
            self.run_review(data)
        self.assertFalse((self.folder / "output").exists())

    def test_source_hash_mismatch_before_output(self):
        data = copy.deepcopy(self.config)
        data["source"]["sha256"] = "0" * 64
        with self.assertRaisesRegex(ValueError, "SHA256"):
            self.run_review(data)
        self.assertFalse((self.folder / "output").exists())

    def test_missing_final_handle_fails(self):
        data = copy.deepcopy(self.config)
        data["evidence"][0]["handle"] = "FFFFFF"
        with self.assertRaisesRegex(ValueError, "missing final handle"):
            self.run_review(data)

    def test_stable_id_mismatch_fails(self):
        p = Path(self.config["readback"]["path"])
        doc = ezdxf.readfile(p)
        doc.appids.new("TY_SITE_PLAN")
        doc.entitydb[self.road.dxf.handle].set_xdata("TY_SITE_PLAN", [(1000, "other-boundary")])
        doc.saveas(p)
        self.config["readback"]["sha256"] = sha256(p)
        with self.assertRaisesRegex(ValueError, "XDATA id"):
            self.run_review()

    def test_holdout_construction_point_rejected(self):
        data = copy.deepcopy(self.config)
        data["samples"][0]["source"] = [20, 40]
        with self.assertRaisesRegex(ValueError, "construction point"):
            self.run_review(data)

    def test_revisions_retained_and_construction_separate(self):
        data = copy.deepcopy(self.config)
        data["samples"][0]["kind"] = "review"
        data["samples"][0]["revisions"] = [{"source": [81, 43], "reason": "Corrected source observation"}]
        data["samples"].append({"id": "construction", "evidence_id": "west", "kind": "construction", "source": [20, 40]})
        report = self.run_review(data)
        self.assertEqual(report["samples"][0]["revisions"], data["samples"][0]["revisions"])
        self.assertEqual(report["statistics"]["review"]["count"], 1)
        self.assertEqual(report["statistics"]["holdout"]["count"], 0)
        self.assertEqual(report["statistics"]["construction"]["count"], 1)

    def test_window_and_tangent_restrict_match(self):
        data = copy.deepcopy(self.config)
        data["samples"][0]["search_window"] = [70, 41, 90, 43]
        report = self.run_review(data)
        self.assertEqual(report["samples"][0]["status"], "review_required")
        primitive = {"kind": "line", "start": (20, 40), "end": (180, 40), "segment": 0}
        sample = {"source": [80, 42], "tangent": [0, 1], "max_tangent_deg": 20}
        self.assertEqual(sample_distance(sample, [primitive])["status"], "review_required")

    def test_no_implicit_closing_and_segment_range(self):
        doc = ezdxf.new("R2018")
        poly = doc.modelspace().add_lwpolyline([(0, 0), (10, 0), (10, 10)], close=False)
        t = SimilarityTransform.from_data(self.config)
        ps = primitives(poly, t)
        self.assertEqual(len(ps), 2)
        d = sample_distance({"source": [0, -10], "segments": [0, 0]}, ps)
        self.assertAlmostEqual(d["distance_px"], 10)
        with self.assertRaisesRegex(ValueError, "nonexistent"):
            sample_distance({"source": [0, 0], "segments": [2, 2]}, ps)

    def test_true_bulge_and_circle_analytic_distance(self):
        doc = ezdxf.new("R2018")
        m = doc.modelspace()
        p = m.add_lwpolyline([(10, 0, 1), (-10, 0, 0)], format="xyb")
        t = SimilarityTransform.from_data(self.config)
        primitive = primitives(p, t)[0]
        self.assertAlmostEqual(nearest((0, -10), primitive)[0], 0, places=10)
        c = m.add_circle((60, -60), 12)
        self.assertAlmostEqual(nearest((72, 60), primitives(c, t)[0])[0], 0)

    def test_refuse_overwrite(self):
        self.run_review()
        with self.assertRaisesRegex(ValueError, "must be new"):
            review(self.folder / "output.json", self.folder / "output")

    def test_unsupported_overlay_entity_is_explicit(self):
        p = Path(self.config["readback"]["path"])
        doc = ezdxf.readfile(p)
        doc.modelspace().add_spline([(10, -20), (20, -10), (30, -20)])
        doc.saveas(p)
        self.config["readback"]["sha256"] = sha256(p)
        report = self.run_review()
        self.assertTrue(any(row["type"] == "SPLINE" for row in report["skipped"]))

    def test_config_parse_hash_race_is_rejected(self):
        p = self.folder / "race.json"
        write_json_new(p, self.config)
        original = Path.read_bytes
        changed = False
        def read_then_change(path):
            nonlocal changed
            result = original(path)
            if path == p and not changed:
                changed = True
                new = copy.deepcopy(self.config)
                new["calibration_status"] = "checked"
                p.write_text(json.dumps(new), encoding="utf8")
            return result
        with patch.object(Path, "read_bytes", read_then_change):
            with self.assertRaisesRegex(ValueError, "config changed"):
                review(p, self.folder / "race_output")
        self.assertFalse((self.folder / "race_output").exists())

    def test_text_default_crop_includes_rotated_preview_extent(self):
        data = copy.deepcopy(self.config)
        data["evidence"].append({"id": "text_1", "handle": self.text.dxf.handle, "layer": "0", "type": "TEXT"})
        report = self.run_review(data)
        row = next(r for r in report["evidence"] if r["id"] == "text_1")
        left, top, right, bottom = row["source_crop"]
        self.assertGreater(right - left, 15)
        self.assertGreater(bottom - top, 15)

    def test_nonzero_z_is_explicitly_skipped_without_xy_projection(self):
        p = Path(self.config["readback"]["path"])
        doc = ezdxf.readfile(p)
        raised = doc.modelspace().add_line((10, -10, 20), (80, -10, 60))
        doc.saveas(p)
        self.config["readback"]["sha256"] = sha256(p)
        report = self.run_review()
        item = next(r for r in report["skipped"] if r["handle"] == raised.dxf.handle)
        self.assertIn("XY projection was not performed", item["reason"])


def main():
    global WORK
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work-dir", required=True, type=Path)
    args = parser.parse_args()
    WORK = args.work_dir.resolve()
    WORK.mkdir(exist_ok=False)
    result = unittest.TextTestRunner(verbosity=2).run(unittest.defaultTestLoader.loadTestsFromTestCase(ReviewTest))
    write_json_new(WORK / "test_result.json",
                   {"tests_run": result.testsRun, "failures": len(result.failures), "errors": len(result.errors),
                    "passed": result.wasSuccessful(), "scope": "synthetic offline only; no native CAD or whole-source acceptance"})
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(main())
