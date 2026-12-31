"""Synthetic tests for visible overlay deliverables. Does not certify PDF contents."""
import argparse
import copy
import json
from pathlib import Path
import tempfile
import unittest

from calibrate import write_json_new
from package_delivery import plan, copy_package, sha256

WORK = None


class DeliveryExtrasTest(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp(prefix=self._testMethodName + "_", dir=WORK))
        contents = {
            "drawing.dxf": b"0\nSECTION\n2\nENTITIES\n0\nENDSEC\n0\nEOF\n",
            "drawing.pdf": b"%PDF-1.4\nsynthetic header fixture\n",
            "overlay.pdf": b"%PDF-1.4\nsynthetic overlay fixture\n",
            "overlay.png": b"\x89PNG\r\n\x1a\nsynthetic header fixture",
            "details.pdf": b"%PDF-1.4\nsynthetic detail fixture\n",
        }
        for name, data in contents.items():
            (self.folder / name).write_bytes(data)
        self.data = {
            "schema_version": 1, "project": "Synthetic site",
            "sheets": [{
                "id": "S1", "building": "Site", "title": "Plan", "version": "T1",
                "status": "review_draft",
                "checks": {k: "pending" for k in
                           ("identity", "coverage", "dimensions", "native_reopen", "pdf_visual")},
                "unresolved": ["Synthetic evidence only"],
                "required_roles": ["dxf", "pdf", "overlay", "detail"],
                "required_overlay_formats": ["png", "pdf"],
                "files": [self.asset(role, name) for role, name in (
                    ("dxf", "drawing.dxf"), ("pdf", "drawing.pdf"),
                    ("overlay", "overlay.pdf"), ("overlay", "overlay.png"),
                    ("detail", "details.pdf"))],
            }],
        }

    def asset(self, role, name):
        return {"role": role, "path": name, "sha256": sha256(self.folder / name)}

    def preflight(self, data=None):
        path = self.folder / "manifest.json"
        path.write_text(json.dumps(data or self.data), encoding="utf8")
        return plan(path, self.folder / "delivery")

    def test_root_paths_and_copy(self):
        result = self.preflight()
        self.assertFalse((self.folder / "delivery").exists())
        self.assertTrue(all("/" not in row["destination"] for row in result["files"]))
        self.assertEqual(sum("_overlay.pdf" in row["destination"] for row in result["files"]), 1)
        copy_package(result)
        self.assertTrue((self.folder / "delivery" / "Site_S1_Plan_T1_overlay.pdf").is_file())
        with self.assertRaises(FileExistsError):
            self.preflight()

    def test_png_alone_cannot_satisfy_required_overlay_pdf(self):
        self.data["sheets"][0]["files"].pop(2)
        with self.assertRaisesRegex(ValueError, "missing overlay formats"):
            self.preflight()

    def test_overlay_cannot_satisfy_clean_pdf(self):
        self.data["sheets"][0]["files"].pop(1)
        with self.assertRaisesRegex(ValueError, "one CAD and one PDF"):
            self.preflight()

    def test_missing_detail(self):
        self.data["sheets"][0]["files"].pop()
        with self.assertRaisesRegex(ValueError, "missing required roles"):
            self.preflight()

    def test_overlay_hash_binding(self):
        (self.folder / "overlay.pdf").write_bytes(b"%PDF-1.4\nchanged")
        with self.assertRaisesRegex(ValueError, "hash mismatch"):
            self.preflight()

    def test_overlay_headers_and_extensions(self):
        (self.folder / "overlay.png").write_bytes(b"not a PNG")
        self.data["sheets"][0]["files"][3] = self.asset("overlay", "overlay.png")
        with self.assertRaisesRegex(ValueError, "PNG header missing"):
            self.preflight()
        (self.folder / "detail.dxf").write_bytes((self.folder / "drawing.dxf").read_bytes())
        self.data["sheets"][0]["files"][3] = self.asset("detail", "detail.dxf")
        with self.assertRaisesRegex(ValueError, "detail must be PDF"):
            self.preflight()

    def test_legacy_manifest_unchanged(self):
        data = copy.deepcopy(self.data)
        sheet = data["sheets"][0]
        del sheet["required_roles"], sheet["required_overlay_formats"]
        sheet["files"] = sheet["files"][:2]
        self.assertEqual(len(self.preflight(data)["files"]), 2)


def main():
    global WORK
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work-dir", required=True, type=Path)
    args = parser.parse_args()
    WORK = args.work_dir.resolve()
    WORK.mkdir(exist_ok=False)
    result = unittest.TextTestRunner(verbosity=2).run(
        unittest.defaultTestLoader.loadTestsFromTestCase(DeliveryExtrasTest))
    write_json_new(WORK / "test_result.json", {
        "tests_run": result.testsRun, "failures": len(result.failures),
        "errors": len(result.errors), "passed": result.wasSuccessful(),
        "scope": "synthetic file and manifest behavior only"})
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(main())
