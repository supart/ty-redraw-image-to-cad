#!/usr/bin/env python3
"""Validate an explicit CAD/PDF manifest; copy only with --copy into a NEW folder."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import shutil

from calibrate import write_json_new


def sha256(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def name_part(value):
    if not isinstance(value, str) or not value.strip() or value != value.strip():
        raise ValueError("names must be nonempty strings with no surrounding whitespace")
    if value in (".", "..") or value.endswith((".", " ")) or re.search(r'[<>:"/\\|?*\x00-\x1f]', value):
        raise ValueError(f"unsafe name: {value!r}")
    if value.split(".")[0].upper() in {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}:
        raise ValueError(f"reserved name: {value!r}")
    return value


def plan(manifest_path, destination):
    manifest_path = Path(manifest_path).resolve(strict=True)
    data = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict):
        raise ValueError("manifest JSON root must be an object")
    if data.get("schema_version") != 1:
        raise ValueError("schema_version=1 required")
    project = name_part(data["project"])
    sheets = data.get("sheets")
    if not isinstance(sheets, list) or not sheets:
        raise ValueError("nonempty sheets array required")
    dest = Path(destination).resolve()
    if dest.exists():
        raise FileExistsError(f"destination already exists: {dest}")
    if not dest.parent.is_dir():
        raise ValueError("destination parent must already exist")
    entries, ids, names, source_files, reviews = [], set(), set(), set(), []
    check_names = ("identity", "coverage", "dimensions", "native_reopen", "pdf_visual")
    for sheet in sheets:
        if not isinstance(sheet, dict):
            raise ValueError("each sheet must be an object")
        ident = name_part(sheet["id"])
        if ident.casefold() in ids:
            raise ValueError("duplicate sheet id")
        ids.add(ident.casefold())
        building, title, version = (name_part(sheet[k]) for k in ("building", "title", "version"))
        status = sheet.get("status")
        if status not in ("review_draft", "checked_redraw"):
            raise ValueError("sheet status must be review_draft or checked_redraw")
        checks = sheet.get("checks", {})
        if not isinstance(checks, dict):
            raise ValueError("sheet checks must be an object")
        if set(checks) != set(check_names) or any(checks[k] not in ("checked", "pending") for k in check_names):
            raise ValueError("all five checks must explicitly be checked or pending")
        issues = sheet.get("unresolved", [])
        if not isinstance(issues, list) or any(not isinstance(s, str) or not s.strip() for s in issues):
            raise ValueError("unresolved must be a list of nonempty strings")
        if status == "checked_redraw" and (issues or any(checks[k] != "checked" for k in check_names)):
            raise ValueError("checked_redraw requires all checks and no unresolved issues")
        reviews.append({"id": ident, "building": building, "title": title, "version": version, "status": status, "checks": checks, "unresolved": issues})
        allowed_roles = {"dwg", "dxf", "pdf", "audit", "overlay", "detail"}
        required_roles = sheet.get("required_roles", [])
        overlay_formats = sheet.get("required_overlay_formats", [])
        if (not isinstance(required_roles, list)
                or any(not isinstance(r, str) or r not in allowed_roles for r in required_roles)):
            raise ValueError("required_roles must be an array of supported roles")
        if (not isinstance(overlay_formats, list)
                or any(f not in ("png", "pdf") for f in overlay_formats)):
            raise ValueError("required_overlay_formats must contain png or pdf")
        roles, present_overlay_formats = set(), set()
        stem = "_".join((building, ident, title, version))
        assets = sheet.get("files", [])
        if not isinstance(assets, list):
            raise ValueError("sheet files must be an array")
        for asset in assets:
            if not isinstance(asset, dict):
                raise ValueError("each file must be an object")
            role = asset["role"]
            if role not in allowed_roles:
                raise ValueError(f"unsupported file role: {role}")
            source = Path(asset["path"])
            if not source.is_absolute():
                source = manifest_path.parent / source
            source = source.resolve(strict=True)
            if not source.is_file() or source.stat().st_size <= 0:
                raise ValueError(f"missing or empty file: {source}")
            if source in source_files:
                raise ValueError(f"same source reused for multiple delivery entries: {source}")
            source_files.add(source)
            suffix = source.suffix.lower()
            if role in ("dwg", "dxf", "pdf") and suffix != "." + role:
                raise ValueError(f"role/extension mismatch: {source}")
            if role == "overlay" and suffix not in (".png", ".pdf"):
                raise ValueError(f"overlay must be PNG or PDF: {source}")
            if role == "detail" and suffix != ".pdf":
                raise ValueError(f"detail must be PDF: {source}")
            if role == "audit" and suffix not in (".json", ".csv", ".md", ".txt", ".tsv", ".png", ".log", ".pdf"):
                raise ValueError(f"unsupported audit attachment: {source}")
            with source.open("rb") as stream:
                header = stream.read(1024)
            if (role in ("pdf", "overlay", "detail") and suffix == ".pdf"
                    and b"%PDF-" not in header):
                raise ValueError(f"PDF header missing: {source}")
            if role == "overlay" and suffix == ".png" and not header.startswith(b"\x89PNG\r\n\x1a\n"):
                raise ValueError(f"PNG header missing: {source}")
            if role == "dwg" and not re.match(rb"AC10\d{2}", header):
                raise ValueError(f"DWG header missing: {source}")
            if role == "dxf" and not (header.startswith(b"AutoCAD Binary DXF") or b"SECTION" in header):
                raise ValueError(f"DXF header missing: {source}")
            expected = asset["sha256"]
            if not isinstance(expected, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", expected):
                raise ValueError("each file needs an explicit SHA256")
            actual = sha256(source)
            if actual != expected.lower():
                raise ValueError(f"hash mismatch: {source}")
            variant = ("_" + name_part(asset["variant"]) if "variant" in asset
                       else ("_" + role if role in ("overlay", "detail") else ""))
            filename = name_part(stem + variant + suffix)
            relative = (Path("_audit") / ident / filename) if role == "audit" else Path(filename)
            key = relative.as_posix().casefold()
            if key in names:
                raise ValueError(f"destination collision (add distinct variant): {relative}")
            if len(filename) > 180:
                raise ValueError("delivery filename is too long; shorten sheet title/id")
            names.add(key)
            roles.add(role)
            if role == "overlay":
                present_overlay_formats.add(suffix[1:])
            entries.append({"sheet_id": ident, "role": role, "source": str(source), "destination": relative.as_posix(), "sha256": actual, "bytes": source.stat().st_size})
        if "pdf" not in roles or not ({"dwg", "dxf"} & roles):
            raise ValueError(f"sheet {ident} must have at least one CAD and one PDF")
        if set(required_roles) - roles:
            raise ValueError(f"sheet {ident} missing required roles: {sorted(set(required_roles)-roles)}")
        if set(overlay_formats) - present_overlay_formats:
            raise ValueError(f"sheet {ident} missing overlay formats: {sorted(set(overlay_formats)-present_overlay_formats)}")
    return {"schema_version": 1, "mode": "preflight_only", "project": project, "manifest": str(manifest_path), "manifest_sha256": sha256(manifest_path), "destination": str(dest), "sheets": reviews, "files": entries,
            "limits": "Checks are caller-recorded evidence states. This packager verifies files/hashes/pairing, not drawing content, native opening or engineering accuracy."}


def copy_package(result):
    """No overwrite, no CAD launch; partial failure retained with an explicit marker."""
    dest = Path(result["destination"])
    if sha256(result["manifest"]) != result["manifest_sha256"]:
        raise ValueError("manifest changed after preflight")
    dest.mkdir(exist_ok=False)
    audit_dir = dest / "_audit"
    audit_dir.mkdir()
    done = []
    try:
        for row in result["files"]:
            source = Path(row["source"])
            if sha256(source) != row["sha256"]:
                raise ValueError(f"source changed after preflight: {source}")
            target = dest / row["destination"]
            target.parent.mkdir(parents=True, exist_ok=True)
            with source.open("rb") as inp, target.open("xb") as out:
                shutil.copyfileobj(inp, out)
            if sha256(target) != row["sha256"] or sha256(source) != row["sha256"]:
                raise ValueError(f"copy/source changed while copying: {source}")
            done.append(row["destination"])
        output = {**result, "mode": "copied", "copied_count": len(done)}
        write_json_new(audit_dir / "delivery_index.json", output)
        return output
    except Exception as error:
        write_json_new(audit_dir / "PACKAGE_INCOMPLETE.json", {"status": "incomplete_do_not_send", "completed": done, "error": str(error)})
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("destination", type=Path)
    parser.add_argument("--copy", action="store_true", help="copy to the new destination; default is preflight only")
    parser.add_argument("--out", type=Path, help="optional report path; must not already exist")
    args = parser.parse_args()
    result = None
    try:
        if args.out:
            output = args.out.resolve()
            if args.out.exists() or args.out.is_symlink():
                raise FileExistsError(f"report already exists: {args.out}")
            if not output.parent.is_dir():
                raise ValueError(f"report parent must already exist: {output.parent}")
            if output == args.destination.resolve() or output.is_relative_to(args.destination.resolve()):
                raise ValueError("optional report must be outside the new delivery directory")
        result = plan(args.manifest, args.destination)
        if args.copy:
            result = copy_package(result)
        if args.out:
            write_json_new(args.out, result)
        print(json.dumps(result, ensure_ascii=False, allow_nan=False))
        return 0
    except (ValueError, KeyError, TypeError, OSError) as error:
        failed = {"error": str(error)}
        if result and result.get("mode") == "copied":
            failed.update(status="copied_but_optional_report_failed", copy_completed=True, destination=result["destination"])
        print(json.dumps(failed, ensure_ascii=False))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
