"""End-to-end automated tests for CAD format detection, DXF inspection, view analysis, manifest, verify, and RBZ build."""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

import ezdxf

from cad2su.bim.schema import render_manifest_markdown, validate_manifest
from cad2su.bridge.file_queue import SketchUpFileBridge, verify_readback_against_manifest
from cad2su.cad.dxf_inspector import inspect_cad_file, save_inspection_outputs
from cad2su.cad.format_detect import detect_cad_format
from cad2su.cad.view_analyzer import analyze_views_from_inspection
from cad2su.cli import main as cli_main


def _create_synthetic_multiview_dxf(path: Path) -> Path:
    """Create a realistic architectural DXF with Plan + Elevation + Block ATTRIB + Dim mismatch."""
    doc = ezdxf.new("R2018")
    doc.header["$INSUNITS"] = 4  # mm
    doc.layers.add("A-WALL", color=1)
    doc.layers.add("A-DOOR", color=3)
    doc.layers.add("A-DIMS", color=2)
    doc.layers.add("A-TEXT", color=7)
    frozen_layer = doc.layers.add("A-NOTE-FROZEN", color=8)
    frozen_layer.freeze()

    msp = doc.modelspace()

    # View 1 (Plan): x in [0, 6000], y in [0, 4000]
    msp.add_lwpolyline([(0, 0), (6000, 0), (6000, 4000), (0, 4000)], close=True, dxfattribs={"layer": "A-WALL"})
    msp.add_line((0, 0), (6000, 0), dxfattribs={"layer": "A-WALL"})
    msp.add_line((0, 0), (6000, 0), dxfattribs={"layer": "A-WALL"})  # intentional duplicate
    msp.add_text("一层平面图", dxfattribs={"layer": "A-TEXT", "height": 300, "insert": (2500, -800)})

    # Door block with ATTRIB
    blk = doc.blocks.new(name="DOOR_M1")
    blk.add_line((0, 0), (900, 0), dxfattribs={"layer": "A-DOOR"})
    blk.add_arc((0, 0), 900, 0, 90, dxfattribs={"layer": "A-DOOR"})
    blk.add_attdef("DOOR_CODE", (200, 200), dxfattribs={"height": 150})
    ins = msp.add_blockref("DOOR_M1", (1500, 0), dxfattribs={"layer": "A-DOOR"})
    ins.add_auto_attribs({"DOOR_CODE": "M0921"})

    # Dimension with deliberate text override mismatch (geometry = 6000, override text = "5950")
    dim = msp.add_linear_dim(base=(3000, -400), p1=(0, 0), p2=(6000, 0), override={"dimtxt": 200}, dxfattribs={"layer": "A-DIMS"})
    dim.dimension.dxf.text = "5950"
    dim.render()

    # View 2 (Elevation): x in [20000, 26000], y in [0, 3500] (far enough to cluster separately)
    msp.add_lwpolyline([(20000, 0), (26000, 0), (26000, 3000), (20000, 3000)], close=True, dxfattribs={"layer": "A-WALL"})
    msp.add_text("南立面图", dxfattribs={"layer": "A-TEXT", "height": 300, "insert": (22500, -800)})
    msp.add_mtext("层高3000mm，墙厚200mm", dxfattribs={"layer": "A-NOTE-FROZEN", "insert": (20500, 3300)})

    doc.saveas(path)
    return path


def test_detect_real_workspace_dwg_misnamed_as_dxf() -> None:
    sample = Path(r"D:\SU\单层建筑图.dxf")
    if not sample.is_file():
        return
    info = detect_cad_format(sample)
    assert info.detected_format == "dwg"
    assert info.version_code == "AC1027"
    assert info.extension_mismatch is True
    assert info.is_directly_parseable_by_ezdxf is False


def test_synthetic_multiview_dxf_inspection_and_views(tmp_path: Path) -> None:
    dxf_path = _create_synthetic_multiview_dxf(tmp_path / "sample_arch.dxf")
    insp = inspect_cad_file(dxf_path)
    assert insp["status"] == "ok"
    assert insp["header"]["insunits_name"] == "mm"
    assert insp["summary"]["text_count"] == 3
    assert insp["summary"]["dimension_count"] == 1
    assert insp["summary"]["dimension_mismatch_count"] == 1
    assert insp["summary"]["insert_count"] == 1
    assert insp["summary"]["duplicate_line_count"] == 1

    # Verify block attribute preserved
    door_ins = insp["index"]["inserts"][0]
    assert door_ins["block_name"] == "DOOR_M1"
    assert door_ins["attribs"][0]["tag"] == "DOOR_CODE"
    assert door_ins["attribs"][0]["text"] == "M0921"

    # Verify warning codes surfaced
    warning_codes = {w["code"] for w in insp["warnings"]}
    assert "DIMENSION_TEXT_MISMATCH" in warning_codes
    assert "OFF_OR_FROZEN_LAYERS" in warning_codes
    assert "DUPLICATE_LINES" in warning_codes

    saved = save_inspection_outputs(insp, tmp_path / "data", tmp_path / "reports")
    assert Path(saved["report_md"]).is_file()

    # View clustering should separate Plan & Elevation cleanly
    va = analyze_views_from_inspection(insp)
    assert va["layout_mode"] == "single_file_multi_view"
    assert va["view_count"] == 2
    vtypes = {v["type"] for v in va["views"]}
    assert vtypes == {"plan", "elevation"}


def test_manifest_validation_and_readback_verification(tmp_path: Path) -> None:
    bridge = SketchUpFileBridge(tmp_path)
    manifest = bridge.build_test_room_manifest()
    val = validate_manifest(manifest)
    assert val["valid"] is True
    assert val["ready_for_modeling"] is True
    assert val["ready_count"] == 5

    md = render_manifest_markdown(manifest)
    assert "phase1_test_room" in md
    assert "wall_S_01" in md

    # Simulate SketchUp readback with 1 missing element and 1 dimensional deviation
    simulated_readback = {
        "elements": [
            {"element_id": "slab_L1_01", "bbox_min_mm": [0, 0, -150], "bbox_size_mm": [6000, 4000, 150]},
            {"element_id": "wall_S_01", "bbox_min_mm": [0, 0, 0], "bbox_size_mm": [6000, 200, 3000]},
            {"element_id": "wall_N_02", "bbox_min_mm": [0, 3800, 0], "bbox_size_mm": [6000, 200, 2900]},  # 100mm short!
            {"element_id": "wall_W_03", "bbox_min_mm": [0, 200, 0], "bbox_size_mm": [200, 3600, 3000]},
            # wall_E_04 intentionally missing!
        ]
    }
    report = verify_readback_against_manifest(manifest, simulated_readback)
    assert report["passed"] is False
    assert report["matched_count"] == 3
    assert len(report["missing_elements"]) == 1
    assert report["missing_elements"][0]["element_id"] == "wall_E_04"
    assert len(report["deviation_elements"]) == 1
    assert report["deviation_elements"][0]["element_id"] == "wall_N_02"


def test_package_rbz_contains_cross_version_files(tmp_path: Path) -> None:
    out_rbz = tmp_path / "cad2su_bridge.rbz"
    rc = cli_main(["--workspace", r"D:\SU", "package-rbz", "--out", str(out_rbz)])
    assert rc == 0
    assert out_rbz.is_file()
    with zipfile.ZipFile(out_rbz, "r") as zf:
        names = set(zf.namelist())
    assert "cad2su_bridge.rb" in names
    assert "cad2su_bridge/main.rb" in names
    assert "cad2su_bridge/compat.rb" in names
    assert "cad2su_bridge/units.rb" in names
    assert "cad2su_bridge/materials.rb" in names
    assert "cad2su_bridge/builder.rb" in names
    assert "cad2su_bridge/readback.rb" in names


def test_mcp_server_loads_and_registers_tools() -> None:
    import cad2su.mcp_server.server as srv

    assert srv.mcp.name == "cad2su"
    assert callable(srv.dxf_inspect)
    assert callable(srv.dxf_extract_views)
    assert callable(srv.bim_validate_manifest)
    assert callable(srv.bim_audit_2d)
    assert callable(srv.bim_auto_extract_manifest)
    assert callable(srv.su_doctor)
    assert callable(srv.su_get_env)
    assert callable(srv.su_apply_stage)
    assert callable(srv.su_verify_model)


def test_auto_extract_floor_manifest_and_release_bundle(tmp_path: Path) -> None:
    from cad2su.cad.auto_extractor import auto_extract_floor_manifest
    from cad2su.release import build_release_bundle, run_doctor

    # 1. Synthetic architectural floor with double-line walls (200mm), 0-layer column, and window
    dxf_path = tmp_path / "auto_floor.dxf"
    doc = ezdxf.new("R2018")
    doc.layers.add("A-WALL")
    doc.layers.add("A-WINDOW")
    msp = doc.modelspace()
    # South double-line wall (0..6000, y=0..200)
    msp.add_line((0, 0), (6000, 0), dxfattribs={"layer": "A-WALL"})
    msp.add_line((0, 200), (6000, 200), dxfattribs={"layer": "A-WALL"})
    # West double-line wall (x=0..200, y=200..4000)
    msp.add_line((0, 200), (0, 4000), dxfattribs={"layer": "A-WALL"})
    msp.add_line((200, 200), (200, 4000), dxfattribs={"layer": "A-WALL"})
    # Embedded 600x600 column on layer "0"
    msp.add_lwpolyline([(5400, 3400), (6000, 3400), (6000, 4000), (5400, 4000)], close=True, dxfattribs={"layer": "0"})
    # Window bay on North
    msp.add_line((1500, 3900), (3500, 3900), dxfattribs={"layer": "A-WINDOW"})
    msp.add_line((1500, 4000), (3500, 4000), dxfattribs={"layer": "A-WINDOW"})
    doc.saveas(dxf_path)

    res = auto_extract_floor_manifest(dxf_path, level="F1", floor_height_mm=3600.0, svg_out_path=tmp_path / "auto.svg")
    stats = res["extraction_stats"]
    assert stats["columns"] == 1
    assert stats["horizontal_walls"] >= 1
    assert stats["vertical_walls"] >= 1
    assert stats["windows"] == 1
    assert res["audit_2d"]["passed"] is True
    assert res["audit_2d"]["cad_wall_col_coverage_ratio"] >= 0.95

    # 2. Doctor runs cleanly
    doc_rep = run_doctor(tmp_path)
    assert "checks" in doc_rep and len(doc_rep["checks"]) == 4

    # 3. Release bundle builds clean self-contained Windows ZIP
    rel = build_release_bundle(r"D:\SU", release_version="0.2.0", out_root=tmp_path / "dist")
    zip_path = Path(rel["zip_path"])
    assert zip_path.is_file()
    with zipfile.ZipFile(zip_path, "r") as zf:
        names = set(zf.namelist())
    assert "CAD2SU_v0.2.0/安装向导.bat" in names
    assert "CAD2SU_v0.2.0/环境体检.bat" in names
    assert "CAD2SU_v0.2.0/使用说明.md" in names
    assert "CAD2SU_v0.2.0/cad2su_bridge.rbz" in names
    assert "CAD2SU_v0.2.0/plugin/plugin.json" in names
    assert "CAD2SU_v0.2.0/plugin/skills/cad-to-sketchup/SKILL.md" in names
    assert "CAD2SU_v0.2.0/plugin/rules/AGENTS.md" in names
    assert "CAD2SU_v0.2.0/plugin/assets/logo.svg" in names
    assert "CAD2SU_v0.2.0/app/src/cad2su/cli.py" in names
    # Verify no personal drawings or .venv leaked into release zip
    assert not any(".dwg" in n.lower() or ".venv" in n.lower() for n in names)


def test_audit_2d_catches_omitted_0_layer_column_short_wall_and_phantom_column(tmp_path: Path) -> None:
    from cad2su.cad.audit_2d import audit_manifest_against_dxf_2d

    dxf_path = tmp_path / "core_check.dxf"
    doc = ezdxf.new("R2018")
    doc.layers.add("A-WALL")
    msp = doc.modelspace()
    # Real wall: (800, 0) -> (5000, 0)
    msp.add_line((800, 0), (5000, 0), dxfattribs={"layer": "A-WALL"})
    # Short wall pier (300mm): (150, -300) -> (150, 0)
    msp.add_line((150, -300), (150, 0), dxfattribs={"layer": "A-WALL"})
    # Embedded 650x650 column on layer "0": (150..800, 0..650)
    msp.add_lwpolyline([(150, 0), (800, 0), (800, 650), (150, 650)], close=True, dxfattribs={"layer": "0"})
    doc.saveas(dxf_path)

    # Bad manifest: omits 0-layer column & short wall, and puts a PHANTOM column at (-400..400, 2000..2800)
    bad_manifest = {
        "project_id": "test_audit",
        "units": "mm",
        "elements": [
            {
                "element_id": "wall_main",
                "category": "wall",
                "level": "F1",
                "position": {"x_mm": 800, "y_mm": -100, "z_mm": 0},
                "parameters": {"length_mm": 4200, "thickness_mm": 200, "height_mm": 3000},
                "status": "ready",
            },
            {
                "element_id": "phantom_col",
                "category": "column",
                "level": "F1",
                "position": {"x_mm": -400, "y_mm": 2000, "z_mm": 0},
                "parameters": {"width_mm": 800, "depth_mm": 800, "height_mm": 3000},
                "status": "ready",
            },
        ],
    }
    svg_out = tmp_path / "audit.svg"
    rep = audit_manifest_against_dxf_2d(dxf_path, bad_manifest, z_slice_mm=1500.0, svg_out_path=svg_out)
    assert rep["passed"] is False
    assert rep["phantom_element_count"] == 1
    assert rep["phantom_elements"][0]["element_id"] == "phantom_col"
    assert rep["uncovered_hotspot_count"] >= 1
    assert svg_out.is_file()


def test_real_tarch_protected_dxf_is_diagnosed_cleanly() -> None:
    sample = Path(r"D:\SU\input\1909游客中心建筑图系统好.dxf")
    if not sample.is_file():
        return
    insp = inspect_cad_file(sample)
    assert insp["status"] == "protected_tarch_requires_t3_export"
    codes = {w["code"] for w in insp["warnings"]}
    assert "TARCH_PROTECTED_DRAWING" in codes
    assert "CORRUPT_DIMSTYLE_HANDLE" in codes
    assert insp["summary"]["tarch_protected_count"] >= 1
    assert insp["summary"]["non_space_block_entity_total"] > 1000


