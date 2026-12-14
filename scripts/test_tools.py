#!/usr/bin/env python3
"""Offline synthetic regression tests. Outputs are kept in a new isolated directory."""
from __future__ import annotations

import argparse
import contextlib
import copy
import io
import json
import math
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import ezdxf
from ezdxf.entities import factory
from ezdxf.lldxf.extendedtags import ExtendedTags

from audit_dxf import audit, sha256
from calibrate import calibrate, write_json_new
from package_delivery import plan, copy_package
import package_delivery

WORK = None


def attach_test_association(dim, paths, *, flags=3, backlink=None, snap=1, trans_spatial=0):
    """Build a synthetic DIMASSOC object for serialization and read-back tests."""
    doc = dim.doc
    ext = dim.new_extension_dict()
    owner = ext.dictionary.dxf.handle
    handle = doc.entitydb.next_handle()
    tags = [(0, "DIMASSOC"), (5, handle), (102, "{ACAD_REACTORS"), (330, owner), (102, "}"),
            (330, owner), (100, "AcDbDimAssoc"), (330, backlink or dim.dxf.handle), (90, flags),
            (70, trans_spatial), (71, 0)]
    for path in paths:
        tags.extend([(1, "AcDbOsnapPointRef"), (72, snap)])
        tags.extend((331, ref) for ref in path)
        tags.extend([(73, 2), (91, 0), (40, 0.0), (10, 0.0), (20, 0.0), (30, 0.0), (75, 0)])
    raw = "".join(f"{code}\n{value}\n" for code, value in tags)
    obj = factory.load(ExtendedTags.from_text(raw), doc)
    factory.bind(obj, doc)
    doc.objects.add_object(obj)
    ext["ACAD_DIMASSOC"] = obj


class ToolsTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix=self._testMethodName + "_", dir=WORK))

    def save(self, doc, name="sample.dxf"):
        path = self.dir / name
        doc.saveas(path)
        return path

    def controls(self):
        angle, scale = math.radians(17), 3.5
        a, b = scale * math.cos(angle), scale * math.sin(angle)
        def row(ident, x, y):
            return {"id": ident, "source": [x, y], "target": [a*x+b*y+120, b*x-a*y-70]}
        return {"schema_version": 1, "unit": "mm", "source_y_down": True, "max_residual": 0.05,
                "fit": [row("F1", 0, 0), row("F2", 160, 10), row("F3", 20, 100)], "check": [row("C1", 110, 130)]}

    def test_similarity_and_independent_residual(self):
        data = self.controls()
        result = calibrate(data)
        self.assertEqual(result["status"], "within_requested_residual")
        self.assertAlmostEqual(result["transform"]["scale"], 3.5)
        self.assertAlmostEqual(result["transform"]["rotation_deg"], 17)
        self.assertLess(result["max_residual"], 1e-10)
        data["check"][0]["target"][0] += 2
        self.assertEqual(calibrate(data)["status"], "review_required")

    def test_calibration_degenerate_collinear_and_nonfinite(self):
        data = self.controls()
        data["check"][0]["source"] = data["fit"][0]["source"]
        with self.assertRaises(ValueError):
            calibrate(data)
        data = {"schema_version": 1, "unit": "mm", "max_residual": 1,
                "fit": [{"id": "a", "source": [0, 0], "target": [0, 0]}, {"id": "b", "source": [10, 0], "target": [10, 0]}],
                "check": [{"id": "c", "source": [20, 0], "target": [20, 0]}]}
        self.assertEqual(calibrate(data)["status"], "review_required")
        data["fit"][0]["source"][0] = float("nan")
        with self.assertRaises(ValueError):
            calibrate(data)

    def test_reference_opening_and_suppressed_dimension(self):
        doc = ezdxf.new("R2018", setup=True)
        m = doc.modelspace()
        doc.layers.new("WINDOW")
        doc.blocks.new("TCH_OPENING").add_line((0, 0), (900, 0))
        win = m.add_blockref("TCH_OPENING", (0, 0), dxfattribs={"layer": "WINDOW"})
        dim = m.add_linear_dim(base=(0, 30), p1=(0, 0), p2=(900, 0), text=" ")
        dim.render()
        m.add_text("900", dxfattribs={"insert": (450, 30)})
        path = self.save(doc)
        obj = {"handle": win.dxf.handle, "type": "TCH_OPENING", "source_id": "plan/window"}
        checks = {"dxf_sha256": sha256(path), "reference_objects": [obj]}
        result = audit(path, checks=checks)
        mismatches = [f for f in result["findings"] if f["kind"] == "reference_object_type_mismatch"]
        self.assertEqual([f["actual"] for f in mismatches], ["INSERT"])
        self.assertEqual(result["finding_counts"]["dimension_text_override"], 1)
        self.assertEqual(result["dimensions"][0]["measurement"], 900)
        self.assertEqual(result["native_acceptance"], "not_performed")
        obj["type"] = "INSERT"  # A reference specifying an ordinary 2D block is legitimate.
        self.assertNotIn("reference_object_type_mismatch", audit(path, checks=checks)["finding_counts"])
        obj["handle"] = "FFFFFF"
        self.assertEqual(audit(path, checks=checks)["finding_counts"]["reference_object_type_mismatch"], 1)

    def test_clean_drawing_includes_definitions_and_nested_images(self):
        doc = ezdxf.new("R2018")
        doc.modelspace().add_wipeout([(0, 0), (2, 0), (2, 1), (0, 1)])
        path = self.save(doc, "clean.dxf")
        checks = {"dxf_sha256": sha256(path), "clean_drawing": True, "forbidden_layers": ["scan"]}
        self.assertNotIn("embedded_or_linked_media", audit(path, checks=checks)["finding_counts"])
        doc.layers.add("SCAN")
        doc.add_image_def("unused.jpg", (10, 10))
        image = doc.add_image_def("nested.jpg", (10, 10))
        doc.blocks.new("container").add_image(image, (0, 0), (10, 10))
        doc.add_xref_def("other.dwg", "external")
        path = self.save(doc, "linked.dxf")
        checks["dxf_sha256"] = sha256(path)
        self.assertNotIn("embedded_or_linked_media", audit(path)["finding_counts"])
        counts = audit(path, checks=checks)["finding_counts"]
        self.assertEqual(counts["embedded_or_linked_media"], 3)
        self.assertEqual(counts["external_reference"], 1)
        self.assertEqual(counts["forbidden_layer"], 1)

    def test_geometry_and_input_immutability(self):
        doc = ezdxf.new("R2018")
        m = doc.modelspace()
        m.add_line((0, 0), (100, 0))
        m.add_line((100, 0), (0, 0))
        m.add_line((3, 4), (3, 4))
        m.add_line((10, 10), (10.1, 10))
        m.add_lwpolyline([(0, 0), (10, 10), (0, 10), (10, 0)], close=True)
        path = self.save(doc)
        before = path.read_bytes()
        result = audit(path)
        for finding in ("duplicate_geometry_candidate", "zero_length", "short_segment_candidate", "polyline_self_intersection"):
            self.assertGreater(result["finding_counts"].get(finding, 0), 0)
        self.assertEqual(before, path.read_bytes())
        self.assertEqual(result["native_acceptance"], "not_performed")

    def test_boundary_closure_overlap_and_closed_poly_duplicates(self):
        doc = ezdxf.new()
        doc.layers.new("WALL")
        m = doc.modelspace()
        m.add_lwpolyline([(0, 0), (10, 0), (5, 0)], dxfattribs={"layer": "WALL"})
        m.add_lwpolyline([(20, 0), (30, 0), (30, 10), (20, 10)], close=True)
        m.add_lwpolyline([(30, 10), (30, 0), (20, 0), (20, 10)], close=True)
        path = self.save(doc)
        result = audit(path, checks={"dxf_sha256": sha256(path), "closed_layers": ["WALL"]})
        self.assertEqual(result["finding_counts"]["unclosed_boundary"], 1)
        self.assertEqual(result["finding_counts"]["duplicate_geometry_candidate"], 1)
        self.assertGreater(result["finding_counts"]["polyline_self_intersection"], 0)

    def test_bylayer_and_block_inheritance(self):
        doc = ezdxf.new()
        doc.layers.new("DOOR", dxfattribs={"color": 2})
        block = doc.blocks.new("SWING")
        inherited = block.add_line((0, 0), (900, 0), dxfattribs={"layer": "0", "color": 0})
        m = doc.modelspace()
        m.add_blockref("SWING", (100, 200), dxfattribs={"layer": "DOOR", "rotation": 30})
        bad = m.add_line((0, 0), (100, 100), dxfattribs={"color": 1, "true_color": 0x123456})
        result = audit(self.save(doc))
        flagged = [r["handle"] for r in result["findings"] if r["kind"] == "color_override"]
        self.assertIn(bad.dxf.handle, flagged)
        self.assertNotIn(inherited.dxf.handle, flagged)
        self.assertIn("insert_instance_transform_and_overlap", result["skipped_checks"])

    def test_dimensions_and_identity(self):
        doc = ezdxf.new(setup=True)
        doc.units = 4
        m = doc.modelspace()
        dim = m.add_linear_dim(base=(0, 30), p1=(0, 0), p2=(1200, 0), angle=0)
        dim.render()
        m.add_text("SYNTHETIC / LEVEL A", dxfattribs={"height": 10})
        path = self.save(doc)
        checks = {"dxf_sha256": sha256(path), "expected_units": 4, "identity_texts": ["SYNTHETIC", "LEVEL A"],
                  "dimensions": [{"handle": dim.dimension.dxf.handle, "value": 1200, "unit": "drawing_units", "tolerance": 0.01, "source_id": "synthetic-control"}]}
        result = audit(path, checks=checks)
        self.assertNotIn("dimension_mismatch", result["finding_counts"])
        self.assertEqual(result["dimensions"][0]["measurement"], 1200)
        checks["dimensions"][0]["value"] = 1300
        checks["identity_texts"].append("WRONG BUILDING")
        result = audit(path, checks=checks)
        self.assertEqual(result["finding_counts"]["dimension_mismatch"], 1)
        self.assertEqual(result["finding_counts"]["identity_text_missing"], 1)
        dim.dimension.dxf.text = "1300"
        self.assertEqual(audit(self.save(doc, "override.dxf"))["finding_counts"]["dimension_text_override"], 1)

    def test_model_linear_association_paths_and_opt_in(self):
        doc = ezdxf.new("R2018", setup=True)
        model = doc.modelspace()
        wall = model.add_line((0, 0), (0, 18))
        block = doc.blocks.new("FRAME")
        rail = block.add_line((0, 0), (0, 18))
        insert = model.add_blockref("FRAME", (80, 0))
        dimension = model.add_linear_dim(base=(0, 25), p1=(0, 0), p2=(80, 0))
        dimension.render()
        paths = [[wall.dxf.handle], [insert.dxf.handle, rail.dxf.handle]]
        attach_test_association(dimension.dimension, paths)
        paper = doc.layout().add_linear_dim(base=(0, 25), p1=(0, 0), p2=(80, 0))
        paper.render()
        path = self.save(doc)
        before = sha256(path)
        self.assertTrue(all("association" not in row for row in audit(path)["dimensions"]))
        result = audit(path, linear_associations=True)
        scoped = [row for row in result["dimensions"] if "association" in row]
        self.assertEqual(len(scoped), 1)
        self.assertEqual(result["linear_associations"]["checked"], 1)
        self.assertEqual(result["linear_associations"]["two_paths_resolved"], 1)
        self.assertEqual(scoped[0]["association"]["status"], "two_paths_resolved")
        self.assertEqual(scoped[0]["association"]["paths"], paths)
        self.assertNotIn("linear_dimension_association_review", result["finding_counts"])
        self.assertEqual(result["native_acceptance"], "not_performed")
        self.assertEqual(sha256(path), before)

    def test_equal_readings_with_missing_partial_or_invalid_associations(self):
        doc = ezdxf.new("R2018", setup=True)
        model = doc.modelspace()
        left = model.add_line((0, 0), (0, 10)).dxf.handle
        right = model.add_line((80, 0), (80, 10)).dxf.handle
        frame = doc.blocks.new("FRAME")
        frame.add_line((0, 0), (0, 10))
        insert = model.add_blockref("FRAME", (80, 0)).dxf.handle
        other = doc.blocks.new("OTHER").add_line((0, 0), (0, 10)).dxf.handle
        ordinary = [[left], [right]]
        variants = [
            ("association_object_missing", None, {}),
            ("expected_two_linear_reference_flags", [[left]], {"flags": 1}),
            ("expected_two_point_records", [[left]], {}),
            ("dimension_backlink_mismatch", ordinary, {"backlink": left}),
            ("missing_geometry_reference", [[left], []], {}),
            ("unresolved_geometry_handle", [[left], ["FFF012"]], {}),
            ("geometry_outside_referenced_container", [[left], [insert, other]], {}),
            ("trans_spatial_reference_requires_native_review", ordinary, {"trans_spatial": 1}),
            ("point_reference_requires_native_review", ordinary, {"snap": 6}),
        ]
        expected = {}
        for index, (reason, paths, options) in enumerate(variants):
            dim = model.add_linear_dim(base=(0, 20 + index * 4), p1=(0, 0), p2=(80, 0))
            dim.render()
            if paths is not None:
                attach_test_association(dim.dimension, paths, **options)
            expected[dim.dimension.dxf.handle] = reason
        result = audit(self.save(doc), linear_associations=True)
        self.assertEqual(result["finding_counts"]["linear_dimension_association_review"], len(expected))
        self.assertEqual(result["linear_associations"]["review_required"], len(expected))
        self.assertEqual({row["handle"]: row["association"]["reason"] for row in result["dimensions"]}, expected)
        self.assertTrue(all(row["measurement"] == 80 for row in result["dimensions"]))

    def test_unchecked_curves_hatches_and_cycles_are_explicit(self):
        doc = ezdxf.new()
        m = doc.modelspace()
        m.add_lwpolyline([(0, 0, 1), (100, 0, 0)], format="xyb", close=True)
        m.add_hatch().paths.add_polyline_path([(0, 0), (10, 0), (10, 10)], is_closed=True)
        a, b = doc.blocks.new("A"), doc.blocks.new("B")
        a.add_blockref("B", (0, 0))
        b.add_blockref("A", (0, 0))
        m.add_blockref("A", (0, 0))
        result = audit(self.save(doc))
        self.assertIn("curved_polyline_self_intersection_and_duplicates", result["skipped_checks"])
        self.assertIn("geometry:HATCH", result["skipped_checks"])
        self.assertIn("cyclic_block_reference", result["finding_counts"])
        self.assertEqual(result["status"], "review_required")

    def test_checks_hash_and_output_overwrite_refused(self):
        path = self.save(ezdxf.new())
        with self.assertRaises(ValueError):
            audit(path, checks={"dxf_sha256": "0"*64})
        report = self.dir / "report.json"
        write_json_new(report, {"original": True})
        with self.assertRaises(FileExistsError):
            write_json_new(report, {})
        self.assertEqual(json.loads(report.read_text()), {"original": True})
        invalid = self.dir / "nonfinite.json"
        with self.assertRaises(ValueError):
            write_json_new(invalid, {"value": float("nan")})
        self.assertFalse(invalid.exists())

    def manifest(self):
        path = self.save(ezdxf.new())
        pdf = self.dir / "synthetic.pdf"
        # A minimal PDF byte fixture is only for packaging, not visual/native acceptance.
        pdf.write_bytes(b"%PDF-1.4\n% Synthetic packaging fixture\n%%EOF\n")
        data = {"schema_version": 1, "project": "Synthetic", "sheets": [{
            "id": "S01", "building": "Example", "title": "LevelA", "version": "R1", "status": "review_draft",
            "checks": {k: "pending" for k in ("identity", "coverage", "dimensions", "native_reopen", "pdf_visual")},
            "unresolved": ["Synthetic fixtures have no native or visual acceptance"],
            "files": [{"role": "dxf", "path": path.name, "sha256": sha256(path)}, {"role": "pdf", "path": pdf.name, "sha256": sha256(pdf)}]}]}
        manifest = self.dir / "manifest.json"
        write_json_new(manifest, data)
        return manifest, data

    def test_packaging_dry_run_copy_hashes_and_no_overwrite(self):
        manifest, data = self.manifest()
        dest = self.dir / "delivery"
        result = plan(manifest, dest)
        self.assertFalse(dest.exists())
        output = copy_package(result)
        self.assertEqual(output["mode"], "copied")
        self.assertEqual(len(list(dest.glob("*.dxf"))), 1)
        self.assertEqual(len(list(dest.glob("*.pdf"))), 1)
        self.assertTrue((dest / "_audit" / "delivery_index.json").exists())
        for row in output["files"]:
            self.assertEqual(sha256(dest / row["destination"]), row["sha256"])
        with self.assertRaises(FileExistsError):
            plan(manifest, dest)
        with self.assertRaises(FileExistsError):
            copy_package(result)

    def test_packaging_rejects_bad_hash_pairing_name_and_review_claim(self):
        manifest, data = self.manifest()
        variations = []
        bad = copy.deepcopy(data); bad["sheets"][0]["files"][0]["sha256"] = "0"*64; variations.append(bad)
        bad = copy.deepcopy(data); bad["sheets"][0]["files"].pop(); variations.append(bad)
        bad = copy.deepcopy(data); bad["sheets"][0]["building"] = "../escape"; variations.append(bad)
        bad = copy.deepcopy(data); bad["sheets"][0]["status"] = "checked_redraw"; variations.append(bad)
        for i, bad in enumerate(variations):
            wrong = self.dir / f"bad{i}.json"
            write_json_new(wrong, bad)
            with self.assertRaises(ValueError):
                plan(wrong, self.dir / f"out{i}")
            self.assertFalse((self.dir / f"out{i}").exists())

    def test_partial_copy_marks_failure_and_keeps_sources(self):
        manifest, data = self.manifest()
        result = plan(manifest, self.dir / "partial")
        source = Path(result["files"][1]["source"])
        source.write_bytes(source.read_bytes() + b"% changed after plan")
        with self.assertRaises(ValueError):
            copy_package(result)
        self.assertTrue(source.exists())
        marker = Path(result["destination"]) / "_audit" / "PACKAGE_INCOMPLETE.json"
        self.assertEqual(json.loads(marker.read_text())["status"], "incomplete_do_not_send")

    def test_cli_default_dry_run_and_calibration_exit(self):
        manifest, _ = self.manifest()
        script_dir = Path(__file__).parent
        dest = self.dir / "cli_delivery"
        run = subprocess.run([sys.executable, "-B", str(script_dir / "package_delivery.py"), str(manifest), str(dest)], capture_output=True)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertFalse(dest.exists())
        controls = self.dir / "controls.json"
        write_json_new(controls, self.controls())
        run = subprocess.run([sys.executable, "-B", str(script_dir / "calibrate.py"), str(controls)], capture_output=True)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(json.loads(run.stdout)["status"], "within_requested_residual")

    def test_cli_json_roots_are_input_errors(self):
        bad = self.dir / "bad-root.json"
        write_json_new(bad, [])
        dxf = self.save(ezdxf.new())
        script_dir = Path(__file__).parent
        calls = [("calibrate.py", [str(bad)]), ("audit_dxf.py", [str(dxf), "--checks", str(bad)]),
                 ("package_delivery.py", [str(bad), str(self.dir / "bad_delivery")])]
        for name, args in calls:
            run = subprocess.run([sys.executable, "-B", str(script_dir / name), *args], capture_output=True)
            self.assertEqual(run.returncode, 2, run.stderr)
            self.assertIn("error", json.loads(run.stdout))
            self.assertNotIn(b"Traceback", run.stderr)

    def test_report_preflight_prevents_copy(self):
        manifest, _ = self.manifest()
        script = Path(__file__).parent / "package_delivery.py"
        for name, out in (("missing-parent", self.dir / "absent" / "report.json"), ("same-target", self.dir / "same-target")):
            dest = self.dir / name
            run = subprocess.run([sys.executable, "-B", str(script), str(manifest), str(dest), "--copy", "--out", str(out)], capture_output=True)
            self.assertEqual(run.returncode, 2, run.stderr)
            self.assertFalse(dest.exists())

    def test_copy_success_is_reported_when_optional_report_later_fails(self):
        manifest, _ = self.manifest()
        dest = self.dir / "late-report-failure"
        output = io.StringIO()
        real_write = package_delivery.write_json_new
        def write_with_late_error(path, data):
            if Path(path).name == "optional.json":
                raise PermissionError("simulated late report error")
            return real_write(path, data)
        argv = ["package_delivery.py", str(manifest), str(dest), "--copy", "--out", str(self.dir / "optional.json")]
        with patch.object(sys, "argv", argv), patch.object(package_delivery, "write_json_new", side_effect=write_with_late_error), contextlib.redirect_stdout(output):
            code = package_delivery.main()
        self.assertEqual(code, 2)
        result = json.loads(output.getvalue())
        self.assertTrue(result["copy_completed"])
        self.assertEqual(result["status"], "copied_but_optional_report_failed")
        self.assertTrue((dest / "_audit" / "delivery_index.json").is_file())
        self.assertEqual(len(list(dest.glob("*.dxf"))), 1)


def main():
    global WORK
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work-dir", required=True, type=Path, help="new directory; no cleanup or overwrite")
    args = parser.parse_args()
    WORK = args.work_dir.resolve()
    WORK.mkdir(exist_ok=False)
    result = unittest.TextTestRunner(verbosity=2).run(unittest.defaultTestLoader.loadTestsFromTestCase(ToolsTest))
    write_json_new(WORK / "test_result.json", {"tests_run": result.testsRun, "failures": len(result.failures), "errors": len(result.errors), "passed": result.wasSuccessful(), "scope": "synthetic offline only; no CAD/native/PDF visual acceptance"})
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(main())
