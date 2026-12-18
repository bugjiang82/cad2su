"""Thin MCP Server wrapping cad2su deterministic CAD inspection, BIM validation, and SU 2022+ bridge."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Optional

try:
    from mcp.server.mcpserver import MCPServer as _MCPServer
except ImportError:  # mcp 1.x fallback
    from mcp.server.fastmcp import FastMCP as _MCPServer  # type: ignore[no-redef]

from cad2su.bim.schema import render_manifest_markdown, validate_manifest
from cad2su.bridge.file_queue import SketchUpFileBridge, verify_readback_against_manifest
from cad2su.cad.audit_2d import audit_manifest_against_dxf_2d
from cad2su.cad.auto_extractor import auto_extract_floor_manifest
from cad2su.cad.dxf_inspector import inspect_cad_file, save_inspection_outputs
from cad2su.cad.view_analyzer import analyze_views_from_inspection, save_view_analysis
from cad2su.release import run_doctor

mcp = _MCPServer("cad2su")


def _workspace(workspace_dir: Optional[str] = None) -> Path:
    return Path(workspace_dir or os.environ.get("CAD2SU_WORKSPACE") or ".").resolve()


@mcp.tool()
def dxf_inspect(
    cad_file: str,
    workspace_dir: Optional[str] = None,
    auto_convert_dwg: bool = False,
) -> dict[str, Any]:
    """
    Inspect a DXF/DWG file without modifying it.
    Detects real file format (catches DWG misnamed as .dxf), units, layers, texts, dimensions
    (flagging override-vs-measurement mismatches), blocks/ATTRIBs, XREFs, and proxy entities.
    """
    ws = _workspace(workspace_dir)
    res = inspect_cad_file(
        cad_file,
        auto_convert_dwg=auto_convert_dwg,
        converted_dir=ws / "data" / "converted_dxf",
    )
    saved = save_inspection_outputs(res, ws / "data", ws / "reports")
    return {
        "status": res["status"],
        "format_info": res["format_info"],
        "header": res["header"],
        "warnings": res["warnings"],
        "summary": res["summary"],
        "saved_files": saved,
    }


@mcp.tool()
def dxf_extract_views(
    cad_file: str,
    workspace_dir: Optional[str] = None,
    cluster_gap_mm: Optional[float] = None,
) -> dict[str, Any]:
    """
    Detect single-file multi-view or single-view spatial clusters and classify plan/elevation/section.
    Flags low-confidence or ambiguous views for human confirmation.
    """
    ws = _workspace(workspace_dir)
    insp = inspect_cad_file(cad_file)
    va = analyze_views_from_inspection(insp, cluster_gap_mm=cluster_gap_mm)
    saved = save_view_analysis(va, ws / "data" / f"{Path(cad_file).stem}_views.json")
    va["saved_file"] = saved
    return va


@mcp.tool()
def bim_validate_manifest(
    manifest_json_path: str,
    workspace_dir: Optional[str] = None,
) -> dict[str, Any]:
    """
    Validate a Building Information Manifest JSON (traceability, units, conflicts, confidence)
    and generate a human-reviewable Markdown checklist before modeling.
    """
    ws = _workspace(workspace_dir)
    mpath = Path(manifest_json_path)
    data = json.loads(mpath.read_text(encoding="utf-8"))
    val = validate_manifest(data)
    md = render_manifest_markdown(data)
    md_out = ws / "reports" / f"{mpath.stem}_checklist.md"
    md_out.parent.mkdir(parents=True, exist_ok=True)
    md_out.write_text(md, encoding="utf-8")
    val["checklist_md"] = str(md_out)
    return val


@mcp.tool()
def bim_audit_2d(
    dxf_file: str,
    manifest_json_path: str,
    x0: float = 0.0,
    y0: float = 0.0,
    z_slice_mm: float = 1500.0,
    region_bbox: Optional[list[float]] = None,
    tolerance_mm: float = 140.0,
    workspace_dir: Optional[str] = None,
) -> dict[str, Any]:
    """
    Pre-model 2D overlay audit: compares manifest walls/columns/windows against raw CAD DXF lines
    (including short piers >= 100mm and 0-layer closed column boxes). Detects BOTH omitted CAD walls
    and phantom/misplaced manifest elements, and emits a zoomable color-coded SVG overlay.
    """
    ws = _workspace(workspace_dir)
    manifest = json.loads(Path(manifest_json_path).read_text(encoding="utf-8"))
    bbox_t = tuple(float(v) for v in region_bbox) if region_bbox and len(region_bbox) == 4 else None
    svg_out = ws / "reports" / f"{Path(manifest_json_path).stem}_audit_2d_z{int(z_slice_mm)}.svg"
    rep = audit_manifest_against_dxf_2d(
        dxf_file,
        manifest,
        x0=x0,
        y0=y0,
        z_slice_mm=z_slice_mm,
        region_bbox=bbox_t,  # type: ignore[arg-type]
        tolerance_mm=tolerance_mm,
        svg_out_path=svg_out,
    )
    rep_json = ws / "reports" / f"{Path(manifest_json_path).stem}_audit_2d_z{int(z_slice_mm)}.json"
    rep_json.write_text(json.dumps(rep, ensure_ascii=False, indent=2), encoding="utf-8")
    rep["report_json"] = str(rep_json)
    return rep


@mcp.tool()
def bim_auto_extract_manifest(
    dxf_file: str,
    project_id: Optional[str] = None,
    level: str = "F1",
    z_base_mm: float = 0.0,
    floor_height_mm: float = 3600.0,
    x0: float = 0.0,
    y0: float = 0.0,
    region_bbox: Optional[list[float]] = None,
    workspace_dir: Optional[str] = None,
) -> dict[str, Any]:
    """
    Automatically extract a first-pass Building Information Manifest (columns, paired double-line walls >=100mm,
    windows, floor slab) from any standard ASCII/T3 DXF floor plan AND immediately run 2D overlay audit.
    """
    ws = _workspace(workspace_dir)
    bbox_t = tuple(float(v) for v in region_bbox) if region_bbox and len(region_bbox) == 4 else None
    stem = Path(dxf_file).stem
    out_manifest = ws / "data" / f"{stem}_{level}_auto_manifest.json"
    svg_out = ws / "reports" / f"{stem}_{level}_auto_audit_2d.svg"
    res = auto_extract_floor_manifest(
        dxf_file,
        project_id=project_id,
        level=level,
        z_base_mm=z_base_mm,
        floor_height_mm=floor_height_mm,
        x0=x0,
        y0=y0,
        region_bbox=bbox_t,  # type: ignore[arg-type]
        run_audit_2d=True,
        svg_out_path=svg_out,
    )
    out_manifest.parent.mkdir(parents=True, exist_ok=True)
    out_manifest.write_text(json.dumps(res["manifest"], ensure_ascii=False, indent=2), encoding="utf-8")
    md_out = ws / "reports" / f"{out_manifest.stem}_checklist.md"
    md_out.parent.mkdir(parents=True, exist_ok=True)
    md_out.write_text(render_manifest_markdown(res["manifest"]), encoding="utf-8")
    return {
        "status": "ok",
        "manifest_json": str(out_manifest),
        "checklist_md": str(md_out),
        "extraction_stats": res["extraction_stats"],
        "audit_2d": res["audit_2d"],
    }


@mcp.tool()
def su_doctor(workspace_dir: Optional[str] = None) -> dict[str, Any]:
    """Check Python deps, ODA DWG converter, installed SketchUp 2022+ versions, and live bridge heartbeat."""
    return run_doctor(_workspace(workspace_dir))


@mcp.tool()
def su_get_env(workspace_dir: Optional[str] = None) -> dict[str, Any]:
    """Read connected SketchUp 2022+ version, Ruby version, and capability matrix from su_env.json."""
    bridge = SketchUpFileBridge(_workspace(workspace_dir))
    return bridge.read_su_env()


@mcp.tool()
def su_apply_stage(
    manifest_json_path: str,
    stage: str = "all",
    workspace_dir: Optional[str] = None,
    wait_seconds: float = 20.0,
) -> dict[str, Any]:
    """
    Submit a validated Building Information Manifest to SketchUp 2022+ via file queue.
    Blocks execution if the manifest has unresolved conflicts or validation errors.
    """
    ws = _workspace(workspace_dir)
    manifest = json.loads(Path(manifest_json_path).read_text(encoding="utf-8"))
    val = validate_manifest(manifest)
    if not val["ready_for_modeling"]:
        return {
            "status": "blocked_by_validation",
            "message": "Resolve manifest errors, conflicts, or unconfirmed elements before modeling.",
            "validation": val,
        }
    bridge = SketchUpFileBridge(ws)
    submitted = bridge.submit_job("apply_manifest", {"manifest": manifest, "stage": stage})
    if wait_seconds > 0:
        return {"submitted": submitted, "result": bridge.wait_for_result(submitted["job_id"], timeout_sec=wait_seconds)}
    return {"submitted": submitted}


@mcp.tool()
def su_verify_model(
    manifest_json_path: str,
    readback_json_path: Optional[str] = None,
    workspace_dir: Optional[str] = None,
    request_fresh_readback: bool = False,
    wait_seconds: float = 20.0,
) -> dict[str, Any]:
    """
    Verify SketchUp model readback geometry/dimensions/positions against the Building Information Manifest.
    Reports missing elements, dimensional deviations, duplicates, and traceability coverage.
    """
    ws = _workspace(workspace_dir)
    bridge = SketchUpFileBridge(ws)
    manifest = json.loads(Path(manifest_json_path).read_text(encoding="utf-8"))

    if request_fresh_readback:
        sub = bridge.submit_job("readback_model", {})
        res = bridge.wait_for_result(sub["job_id"], timeout_sec=wait_seconds)
        if res.get("status") != "ok":
            return {"status": "readback_pending_or_failed", "result": res}
        readback = res["data"]
    else:
        rb_path = Path(readback_json_path or (ws / "results" / "latest_readback.json"))
        if not rb_path.is_file():
            return {"status": "error", "message": f"Readback JSON not found: {rb_path}"}
        readback = json.loads(rb_path.read_text(encoding="utf-8"))

    report = verify_readback_against_manifest(manifest, readback)
    out_file = ws / "reports" / f"{manifest.get('project_id', 'model')}_verification.json"
    out_file.parent.mkdir(parents=True, exist_ok=True)
    out_file.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    report["report_file"] = str(out_file)
    return report


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
