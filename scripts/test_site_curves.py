#!/usr/bin/env python3
"""Synthetic regression for the optional analytic curve checks. No CAD is launched."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import subprocess
import sys
import unittest

import ezdxf

from audit_dxf import audit, sha256
from site_curve_audit import audit_curves

WORK = None


class CurveTests(unittest.TestCase):
    def new(self):
        doc = ezdxf.new("R2018")
        doc.units = 4
        return doc, doc.modelspace()

    def test_partial_line_overlap_cross_layer(self):
        doc, m = self.new()
        doc.layers.new("OTHER")
        m.add_line((0, 0), (10, 0))
        m.add_line((5, 0), (15, 0), dxfattribs={"layer": "OTHER"})
        r = audit_curves(doc)
        self.assertEqual(r["finding_counts"], {"curve_overlap_candidate": 1})
        self.assertAlmostEqual(r["findings"][0]["overlap_length"], 5)

    def test_shared_endpoint_and_tangent_contacts(self):
        doc, m = self.new()
        m.add_line((0, 0), (10, 0))
        m.add_line((10, 0), (10, 5))
        m.add_circle((30, 0), 5)
        m.add_line((20, 5), (40, 5))
        r = audit_curves(doc)
        self.assertEqual(r["findings"], [])
        self.assertEqual(r["contacts"]["shared_endpoint_contacts"], 1)
        self.assertEqual(r["contacts"]["tangent_contacts"], 1)

    def test_circle_tangent_is_not_overlap(self):
        doc, m = self.new()
        m.add_circle((0, 0), 5)
        m.add_circle((10, 0), 5)
        r = audit_curves(doc)
        self.assertEqual(r["findings"], [])
        self.assertEqual(r["contacts"]["tangent_contacts"], 1)

    def test_crossing_and_t_junction_are_candidates(self):
        doc, m = self.new()
        m.add_line((0, 0), (10, 0))
        m.add_line((5, -5), (5, 5))
        m.add_line((8, 0), (8, 5))
        r = audit_curves(doc)
        self.assertEqual({f["contact"] for f in r["findings"]}, {"crossing", "junction"})

    def test_same_circle_arc_overlap_across_zero(self):
        doc, m = self.new()
        m.add_arc((0, 0), 10, 350, 30)
        m.add_arc((0, 0), 10, 10, 50)
        r = audit_curves(doc)
        self.assertEqual(r["finding_counts"], {"curve_overlap_candidate": 1})
        self.assertAlmostEqual(r["findings"][0]["overlap_length"], 10 * 20 * 3.141592653589793 / 180)

    def test_reverse_bulges_have_same_geometric_arc(self):
        doc, m = self.new()
        m.add_lwpolyline([(0, 0, 1), (10, 0, 0)], format="xyb")
        m.add_lwpolyline([(10, 0, -1), (0, 0, 0)], format="xyb")
        r = audit_curves(doc)
        self.assertEqual(r["finding_counts"], {"curve_overlap_candidate": 1})
        self.assertAlmostEqual(r["findings"][0]["overlap_length"], 5 * 3.141592653589793)

    def test_full_circle_and_partial_arc(self):
        doc, m = self.new()
        m.add_circle((0, 0), 10)
        m.add_arc((0, 0), 10, 340, 20)
        r = audit_curves(doc)
        self.assertEqual(r["finding_counts"], {"curve_overlap_candidate": 1})

    def test_circle_circle_crossings_are_both_reported(self):
        doc, m = self.new()
        m.add_circle((0, 0), 5)
        m.add_circle((6, 0), 5)
        r = audit_curves(doc)
        self.assertEqual(r["finding_counts"], {"curve_intersection_candidate": 2})
        self.assertTrue(all(f["contact"] == "crossing" for f in r["findings"]))

    def test_major_bulge_arc_is_not_shortened(self):
        doc, m = self.new()
        m.add_lwpolyline([(0, 0, 2), (10, 0, 0)], format="xyb")
        m.add_line((5, -20), (5, 20))
        r = audit_curves(doc)
        self.assertEqual(r["finding_counts"], {"curve_intersection_candidate": 1})
        self.assertAlmostEqual(r["findings"][0]["point"][1], -10)

    def test_complementary_arcs_only_share_endpoints(self):
        doc, m = self.new()
        m.add_arc((0, 0), 10, 0, 180)
        m.add_arc((0, 0), 10, 180, 360)
        r = audit_curves(doc)
        self.assertEqual(r["findings"], [])
        self.assertEqual(r["contacts"]["shared_endpoint_contacts"], 2)

    def test_self_intersection_with_arc(self):
        doc, m = self.new()
        m.add_lwpolyline([(0, 0, 1), (10, 0, 0), (0, -10, 0)], format="xyb")
        r = audit_curves(doc)
        self.assertTrue(any(f["same_entity"] and f["contact"] == "crossing" for f in r["findings"]))

    def test_negative_z_ocs(self):
        doc, m = self.new()
        m.add_arc((0, 0), 10, 0, 90, dxfattribs={"extrusion": (0, 0, -1)})
        m.add_arc((0, 0), 10, 90, 180)
        r = audit_curves(doc)
        self.assertEqual(r["finding_counts"], {"curve_overlap_candidate": 1})

    def test_different_planes_and_containers_are_separate(self):
        doc, m = self.new()
        m.add_line((0, 0, 0), (10, 0, 0))
        m.add_line((0, 0, 2), (10, 0, 2))
        b = doc.blocks.new("SYNTHETIC")
        b.add_line((0, 0), (10, 0))
        self.assertEqual(audit_curves(doc)["findings"], [])

    def test_oblique_and_degenerate_are_explicitly_skipped(self):
        doc, m = self.new()
        m.add_arc((0, 0), 10, 0, 90, dxfattribs={"extrusion": (0, 1, 1)})
        m.add_lwpolyline([(0, 0), (10, 0), (0, 0)], close=True)
        r = audit_curves(doc)
        self.assertIn("entity_not_checked:oblique_or_invalid_ocs", r["skipped_checks"])
        self.assertIn("entity_not_checked:degenerate_segment", r["skipped_checks"])
        self.assertEqual(r["status"], "review_required")

    def test_primitive_pair_and_finding_budgets(self):
        doc, m = self.new()
        for r in range(1, 10):
            m.add_circle((0, 0), r)
        self.assertIn("primitive_budget_exhausted", audit_curves(doc, max_primitives=3)["skipped_checks"])
        r = audit_curves(doc, max_pairs=2)
        self.assertEqual(r["pair_tests"], 2)
        self.assertIn("pair_budget_exhausted", r["skipped_checks"])
        m.add_line((-20, 0), (20, 0))
        r = audit_curves(doc, max_findings=1)
        self.assertEqual(len(r["findings"]), 1)
        self.assertIn("finding_budget_exhausted", r["skipped_checks"])

    def test_input_unchanged_and_old_default_compatible(self):
        doc, m = self.new()
        m.add_lwpolyline([(0, 0, 1), (10, 0, 0)], format="xyb")
        path = WORK / "synthetic_curve.dxf"
        doc.saveas(path)
        before = sha256(path)
        legacy = audit(path)
        self.assertIn("curved_polyline_self_intersection_and_duplicates", legacy["skipped_checks"])
        modern = audit(path, curve_checks=True)
        self.assertNotIn("curved_polyline_self_intersection_and_duplicates", modern["skipped_checks"])
        self.assertEqual(modern["curve_checks"]["primitives_checked"], 1)
        self.assertEqual(modern["native_acceptance"], "not_performed")
        self.assertEqual(modern["source_coverage"], "not_verified")
        self.assertEqual(before, sha256(path))

    def test_invalid_budgets_and_tolerance_are_rejected(self):
        doc, _ = self.new()
        for kwargs in ({"max_pairs": 0}, {"max_primitives": True}, {"max_findings": 0},
                       {"tolerance": float("nan")}, {"tolerance": -1}):
            with self.assertRaises(ValueError):
                audit_curves(doc, **kwargs)

    def test_cli_curves_and_invalid_budget_exit_codes(self):
        doc, m = self.new()
        m.add_lwpolyline([(0, 0, 1), (10, 0, 0)], format="xyb")
        path = WORK / "synthetic_cli_curve.dxf"
        doc.saveas(path)
        script = Path(__file__).with_name("audit_dxf.py")
        run = subprocess.run([sys.executable, "-B", str(script), str(path), "--curve-checks"],
                             capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertEqual(json.loads(run.stdout)["curve_checks"]["primitives_checked"], 1)
        bad = subprocess.run([sys.executable, "-B", str(script), str(path), "--curve-checks", "--curve-max-pairs", "0"],
                             capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(bad.returncode, 2)
        self.assertIn("error", json.loads(bad.stdout))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work-dir", required=True, type=Path)
    args = parser.parse_args()
    global WORK
    WORK = args.work_dir.resolve()
    WORK.mkdir(parents=True, exist_ok=False)
    result = unittest.TextTestRunner(verbosity=2).run(unittest.defaultTestLoader.loadTestsFromTestCase(CurveTests))
    (WORK / "test_result.json").write_text(json.dumps({
        "tests_run": result.testsRun, "failures": len(result.failures), "errors": len(result.errors),
        "passed": result.wasSuccessful(), "scope": "synthetic analytic geometry only; no CAD/native/source visual acceptance"
    }, indent=2), encoding="utf-8")
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(main())
