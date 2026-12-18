"""Command-line interface for cad2su."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from cad2su.bim.schema import render_manifest_markdown, validate_manifest
from cad2su.bridge.file_queue import SketchUpFileBridge, verify_readback_against_manifest
from cad2su.cad.audit_2d import audit_manifest_against_dxf_2d
from cad2su.cad.auto_extractor import auto_extract_floor_manifest
from cad2su.cad.dxf_inspector import inspect_cad_file, save_inspection_outputs
from cad2su.cad.view_analyzer import analyze_views_from_inspection, save_view_analysis
from cad2su.release import build_release_bundle, package_rbz, run_doctor


def _print_json(data: dict) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="cad2su",
        description="Cross-version CAD (DXF/DWG) to SketchUp 2022+ modeling & verification CLI",
    )
    parser.add_argument("--workspace", default=".", help="Workspace root directory (default: current directory)")
    sub = parser.add_subparsers(dest="command", required=True)

    p_inspect = sub.add_parser("inspect", help="Inspect CAD file format, entities, texts, dimensions, blocks, warnings")
    p_inspect.add_argument("cad_file", help="Path to DXF or DWG file")
    p_inspect.add_argument("--auto-convert-dwg", action="store_true", help="Auto-convert DWG if ODA/dwg2dxf is installed")

    p_views = sub.add_parser("views", help="Analyze single-file multi-view or multi-file view boundaries & labels")
    p_views.add_argument("cad_file", help="Path to DXF file")
    p_views.add_argument("--gap-mm", type=float, default=None, help="Optional spatial clustering gap in mm")

    p_mcheck = sub.add_parser("manifest-check", help="Validate a Building Information Manifest JSON and emit checklist")
    p_mcheck.add_argument("manifest_json", help="Path to manifest JSON")

    p_a2d = sub.add_parser("audit-2d", help="Compare manifest 2D footprint against raw DXF walls/columns and emit SVG overlay")
    p_a2d.add_argument("dxf_file", help="Path to ASCII DXF file")
    p_a2d.add_argument("manifest_json", help="Path to manifest JSON")
    p_a2d.add_argument("--x0", type=float, default=0.0, help="Sheet origin X in DXF coordinates (mm)")
    p_a2d.add_argument("--y0", type=float, default=0.0, help="Sheet origin Y in DXF coordinates (mm)")
    p_a2d.add_argument("--z-slice", type=float, default=1500.0, help="Manifest elevation slice Z (mm)")
    p_a2d.add_argument("--bbox", default=None, help="Optional local region bbox 'x1,y1,x2,y2' in mm")
    p_a2d.add_argument("--tol", type=float, default=140.0, help="Matching tolerance in mm (default: 140)")
    p_a2d.add_argument("--svg", default=None, help="Optional output SVG overlay path")

    sub.add_parser("su-env", help="Check connected SketchUp 2022+ environment reported in results/su_env.json")

    p_test = sub.add_parser("su-test-room", help="Submit Phase 1 minimal test room job to SketchUp file queue")
    p_test.add_argument("--wait", type=float, default=0.0, help="Seconds to wait for SketchUp result (0 = submit only)")

    p_apply = sub.add_parser("su-apply", help="Submit a validated Building Information Manifest to SketchUp")
    p_apply.add_argument("manifest_json", help="Path to manifest JSON")
    p_apply.add_argument("--stage", default="all", help="Optional category filter (e.g. wall, slab, all)")
    p_apply.add_argument("--wait", type=float, default=0.0, help="Seconds to wait for SketchUp result")

    p_readback = sub.add_parser("su-readback", help="Request SketchUp to export current model readback JSON")
    p_readback.add_argument("--wait", type=float, default=0.0, help="Seconds to wait for SketchUp result")

    p_clear = sub.add_parser("su-clear", help="Clear all CAD2SU-tagged elements in active SketchUp model")
    p_clear.add_argument("--wait", type=float, default=10.0, help="Seconds to wait for SketchUp result")

    p_verify = sub.add_parser("verify", help="Verify SketchUp readback JSON against Building Information Manifest")
    p_verify.add_argument("manifest_json", help="Path to manifest JSON")
    p_verify.add_argument("readback_json", help="Path to readback JSON from SketchUp")

    p_rbz = sub.add_parser("package-rbz", help="Package su_extension into dist/cad2su_bridge.rbz for SketchUp 2022+")
    p_rbz.add_argument("--out", default=None, help="Output .rbz file path")

    p_auto = sub.add_parser("auto-manifest", help="Auto-extract single-floor manifest (walls/columns/windows/slab) from any DXF + run 2D audit")
    p_auto.add_argument("dxf_file", help="Path to ASCII DXF file")
    p_auto.add_argument("--project-id", default=None, help="Project ID")
    p_auto.add_argument("--level", default="F1", help="Floor level label (default: F1)")
    p_auto.add_argument("--z-base", type=float, default=0.0, help="Floor base elevation in mm (default: 0)")
    p_auto.add_argument("--floor-height", type=float, default=3600.0, help="Floor-to-floor height in mm (default: 3600)")
    p_auto.add_argument("--x0", type=float, default=0.0, help="Local origin X in DXF coordinates (mm)")
    p_auto.add_argument("--y0", type=float, default=0.0, help="Local origin Y in DXF coordinates (mm)")
    p_auto.add_argument("--bbox", default=None, help="Optional local region bbox 'x1,y1,x2,y2' in mm")
    p_auto.add_argument("--out", default=None, help="Output manifest JSON path")

    sub.add_parser("doctor", help="Run Chinese environment health check (Python, ODA, SU 2022+, Bridge)")

    p_rel = sub.add_parser("build-release", help="Build turnkey external release bundle & Windows ZIP under dist/")
    p_rel.add_argument("--version", default="0.2.0", help="Release version string (default: 0.2.0)")

    args = parser.parse_args(argv)
    ws = Path(args.workspace).resolve()

    if args.command == "inspect":
        res = inspect_cad_file(
            args.cad_file,
            auto_convert_dwg=args.auto_convert_dwg,
            converted_dir=ws / "data" / "converted_dxf",
        )
        saved = save_inspection_outputs(res, ws / "data", ws / "reports")
        out = {
            "status": res["status"],
            "format_info": res["format_info"],
            "header": res["header"],
            "warnings": res["warnings"],
            "summary": res["summary"],
            "saved_files": saved,
        }
        _print_json(out)
        return 0 if res["status"] == "ok" else 2

    if args.command == "views":
        insp = inspect_cad_file(args.cad_file)
        va = analyze_views_from_inspection(insp, cluster_gap_mm=args.gap_mm)
        out_path = save_view_analysis(va, ws / "data" / f"{Path(args.cad_file).stem}_views.json")
        va["saved_file"] = out_path
        _print_json(va)
        return 0 if va.get("status") == "ok" else 2

    if args.command == "manifest-check":
        mpath = Path(args.manifest_json)
        data = json.loads(mpath.read_text(encoding="utf-8"))
        val = validate_manifest(data)
        md = render_manifest_markdown(data)
        md_out = ws / "reports" / f"{mpath.stem}_checklist.md"
        md_out.parent.mkdir(parents=True, exist_ok=True)
        md_out.write_text(md, encoding="utf-8")
        val["checklist_md"] = str(md_out)
        _print_json(val)
        return 0 if val["valid"] else 1

    if args.command == "audit-2d":
        manifest = json.loads(Path(args.manifest_json).read_text(encoding="utf-8"))
        bbox_tuple = None
        if args.bbox:
            parts = [float(v.strip()) for v in args.bbox.split(",")]
            if len(parts) != 4:
                raise ValueError("--bbox must have 4 comma-separated floats: x1,y1,x2,y2")
            bbox_tuple = (parts[0], parts[1], parts[2], parts[3])
        svg_path = args.svg or str(ws / "reports" / f"{Path(args.manifest_json).stem}_audit_2d_z{int(args.z_slice)}.svg")
        rep = audit_manifest_against_dxf_2d(
            args.dxf_file,
            manifest,
            x0=args.x0,
            y0=args.y0,
            z_slice_mm=args.z_slice,
            region_bbox=bbox_tuple,
            tolerance_mm=args.tol,
            svg_out_path=svg_path,
        )
        rep_json = ws / "reports" / f"{Path(args.manifest_json).stem}_audit_2d_z{int(args.z_slice)}.json"
        rep_json.parent.mkdir(parents=True, exist_ok=True)
        rep_json.write_text(json.dumps(rep, ensure_ascii=False, indent=2), encoding="utf-8")
        rep["report_json"] = str(rep_json)
        _print_json(rep)
        return 0 if rep["passed"] else 1

    bridge = SketchUpFileBridge(ws)

    if args.command == "su-env":
        _print_json(bridge.read_su_env())
        return 0

    if args.command == "su-test-room":
        manifest = bridge.build_test_room_manifest()
        manifest_file = ws / "data" / "phase1_test_room_manifest.json"
        manifest_file.parent.mkdir(parents=True, exist_ok=True)
        manifest_file.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        submitted = bridge.submit_job("apply_manifest", {"manifest": manifest, "stage": "all"})
        out = {"manifest_file": str(manifest_file), "submitted": submitted}
        if args.wait > 0:
            out["result"] = bridge.wait_for_result(submitted["job_id"], timeout_sec=args.wait)
        _print_json(out)
        return 0

    if args.command == "su-apply":
        manifest = json.loads(Path(args.manifest_json).read_text(encoding="utf-8"))
        val = validate_manifest(manifest)
        if not val["ready_for_modeling"]:
            _print_json({"error": "Manifest is not ready for modeling. Resolve conflicts/errors first.", "validation": val})
            return 2
        submitted = bridge.submit_job("apply_manifest", {"manifest": manifest, "stage": args.stage})
        out = {"submitted": submitted}
        if args.wait > 0:
            out["result"] = bridge.wait_for_result(submitted["job_id"], timeout_sec=args.wait)
        _print_json(out)
        return 0

    if args.command == "su-readback":
        submitted = bridge.submit_job("readback_model", {})
        out = {"submitted": submitted}
        if args.wait > 0:
            out["result"] = bridge.wait_for_result(submitted["job_id"], timeout_sec=args.wait)
        _print_json(out)
        return 0

    if args.command == "su-clear":
        submitted = bridge.submit_job("clear_cad2su", {})
        out = {"submitted": submitted}
        if args.wait > 0:
            out["result"] = bridge.wait_for_result(submitted["job_id"], timeout_sec=args.wait)
        _print_json(out)
        return 0

    if args.command == "verify":
        manifest = json.loads(Path(args.manifest_json).read_text(encoding="utf-8"))
        readback = json.loads(Path(args.readback_json).read_text(encoding="utf-8"))
        report = verify_readback_against_manifest(manifest, readback)
        out_file = ws / "reports" / f"{manifest.get('project_id', 'model')}_verification.json"
        out_file.parent.mkdir(parents=True, exist_ok=True)
        out_file.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        report["report_file"] = str(out_file)
        _print_json(report)
        return 0 if report["passed"] else 1

    if args.command == "package-rbz":
        out_path = Path(args.out) if args.out else (ws / "dist" / "cad2su_bridge.rbz")
        rbz = package_rbz(ws / "su_extension", out_path)
        _print_json({"status": "ok", "rbz_path": str(rbz)})
        return 0

    if args.command == "auto-manifest":
        bbox_tuple = None
        if args.bbox:
            parts = [float(v.strip()) for v in args.bbox.split(",")]
            if len(parts) != 4:
                raise ValueError("--bbox must have 4 comma-separated floats: x1,y1,x2,y2")
            bbox_tuple = (parts[0], parts[1], parts[2], parts[3])
        stem = Path(args.dxf_file).stem
        out_manifest = Path(args.out) if args.out else (ws / "data" / f"{stem}_{args.level}_auto_manifest.json")
        svg_out = ws / "reports" / f"{stem}_{args.level}_auto_audit_2d.svg"
        res = auto_extract_floor_manifest(
            args.dxf_file,
            project_id=args.project_id,
            level=args.level,
            z_base_mm=args.z_base,
            floor_height_mm=args.floor_height,
            x0=args.x0,
            y0=args.y0,
            region_bbox=bbox_tuple,
            run_audit_2d=True,
            svg_out_path=svg_out,
        )
        out_manifest.parent.mkdir(parents=True, exist_ok=True)
        out_manifest.write_text(json.dumps(res["manifest"], ensure_ascii=False, indent=2), encoding="utf-8")
        md_out = ws / "reports" / f"{out_manifest.stem}_checklist.md"
        md_out.parent.mkdir(parents=True, exist_ok=True)
        md_out.write_text(render_manifest_markdown(res["manifest"]), encoding="utf-8")
        summary_out = {
            "status": "ok",
            "manifest_json": str(out_manifest),
            "checklist_md": str(md_out),
            "extraction_stats": res["extraction_stats"],
            "audit_2d": res["audit_2d"],
        }
        _print_json(summary_out)
        return 0

    if args.command == "doctor":
        _print_json(run_doctor(ws))
        return 0

    if args.command == "build-release":
        _print_json(build_release_bundle(ws, release_version=args.version))
        return 0

    return 1


if __name__ == "__main__":
    sys.exit(main())
