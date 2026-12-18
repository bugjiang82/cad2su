"""Generic automatic architectural CAD-to-BIM manifest extractor.

Extracts columns (including 0-layer & HATCH/SOLID/3DFACE fills), paired double-line walls
(down to >= 100mm short piers), window bays, and floor slab envelope from ANY standard
ASCII DXF or TArch-T3 converted DXF without writing project-specific Python scripts.
"""

from __future__ import annotations

import json
import math
from collections import defaultdict
from pathlib import Path
from typing import Any, Optional

import ezdxf

from cad2su.cad.audit_2d import SKIP_BLOCKS, audit_manifest_against_dxf_2d
from cad2su.cad.dxf_inspector import _safe_dimstyle_loader


def _merge_intervals(intervals: list[tuple[float, float]], gap: float = 15.0) -> list[tuple[float, float]]:
    if not intervals:
        return []
    ordered = sorted((min(a, b), max(a, b)) for a, b in intervals)
    merged: list[list[float]] = [[ordered[0][0], ordered[0][1]]]
    for a, b in ordered[1:]:
        if a <= merged[-1][1] + gap:
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])
    return [(round(a, 1), round(b, 1)) for a, b in merged]


def _pair_parallel_wall_lines(
    lines_by_coord: dict[float, list[tuple[float, float]]],
    *,
    min_thick: float = 80.0,
    max_thick: float = 650.0,
    min_overlap: float = 100.0,
) -> list[tuple[float, float, float, float]]:
    """
    Pair parallel wall face lines into solid rectangular bands:
    Returns list of (coord_min, coord_max, span_start, span_end).
    """
    coords = sorted(lines_by_coord.keys())
    merged_map = {c: _merge_intervals(lines_by_coord[c]) for c in coords}
    used_intervals: dict[float, list[tuple[float, float]]] = defaultdict(list)
    walls: list[tuple[float, float, float, float]] = []

    def _is_already_used(c: float, a: float, b: float) -> bool:
        for ua, ub in used_intervals[c]:
            ov = min(b, ub) - max(a, ua)
            if ov > 0.6 * (b - a):
                return True
        return False

    for i, c1 in enumerate(coords):
        for j in range(i + 1, len(coords)):
            c2 = coords[j]
            thick = c2 - c1
            if thick < min_thick:
                continue
            if thick > max_thick:
                break
            # Find overlapping spans between c1 and c2
            for a1, b1 in merged_map[c1]:
                if _is_already_used(c1, a1, b1):
                    continue
                for a2, b2 in merged_map[c2]:
                    ov_a = max(a1, a2)
                    ov_b = min(b1, b2)
                    if ov_b - ov_a >= min_overlap:
                        if _is_already_used(c2, ov_a, ov_b):
                            continue
                        walls.append((round(c1, 1), round(c2, 1), round(ov_a, 1), round(ov_b, 1)))
                        used_intervals[c1].append((ov_a, ov_b))
                        used_intervals[c2].append((ov_a, ov_b))
    return walls


def _dedup_boxes(
    boxes: list[tuple[float, float, float, float, str]],
    center_tol: float = 150.0,
) -> list[tuple[float, float, float, float, str]]:
    unique: list[tuple[float, float, float, float, str]] = []
    for x1, y1, x2, y2, layer in sorted(boxes):
        cx, cy = (x1 + x2) / 2.0, (y1 + y2) / 2.0
        if any(
            abs(cx - (u[0] + u[2]) / 2.0) < center_tol
            and abs(cy - (u[1] + u[3]) / 2.0) < center_tol
            and abs((x2 - x1) - (u[2] - u[0])) < 200.0
            for u in unique
        ):
            continue
        unique.append((round(x1, 1), round(y1, 1), round(x2, 1), round(y2, 1), layer))
    return unique


def auto_extract_floor_manifest(
    dxf_path: str | Path,
    *,
    project_id: Optional[str] = None,
    level: str = "F1",
    z_base_mm: float = 0.0,
    floor_height_mm: float = 3600.0,
    slab_thickness_mm: float = 200.0,
    window_sill_mm: float = 900.0,
    window_height_mm: float = 2100.0,
    x0: float = 0.0,
    y0: float = 0.0,
    region_bbox: Optional[tuple[float, float, float, float]] = None,
    run_audit_2d: bool = True,
    svg_out_path: Optional[str | Path] = None,
) -> dict[str, Any]:
    """
    Automatically extract a complete single-floor Building Information Manifest from any DXF plan:
    - Columns (A-COLUMN, 0-layer closed rectangles, HATCH/SOLID/3DFACE column fills)
    - Paired double-line walls (>= 100mm, horizontal & vertical)
    - Window bays (A-WINDOW / CURT layers)
    - Floor slab envelope
    Optionally runs `audit_manifest_against_dxf_2d` immediately for zero-guesswork quality feedback.
    """
    src = Path(dxf_path).resolve()
    pid = project_id or f"{src.stem}_auto"
    warnings_tmp: list[dict[str, Any]] = []
    with _safe_dimstyle_loader(warnings_tmp):
        doc = ezdxf.readfile(str(src))

    h_wall_lines: dict[float, list[tuple[float, float]]] = defaultdict(list)
    v_wall_lines: dict[float, list[tuple[float, float]]] = defaultdict(list)
    h_win_lines: dict[float, list[tuple[float, float]]] = defaultdict(list)
    v_win_lines: dict[float, list[tuple[float, float]]] = defaultdict(list)
    raw_columns: list[tuple[float, float, float, float, str]] = []

    def _in_region(minx: float, miny: float, maxx: float, maxy: float) -> bool:
        if region_bbox is None:
            return True
        rx1, ry1, rx2, ry2 = region_bbox
        return not (maxx < rx1 or minx > rx2 or maxy < ry1 or miny > ry2)

    def _add_segment(x1: float, y1: float, x2: float, y2: float, layer: str) -> None:
        if not _in_region(min(x1, x2), min(y1, y2), max(x1, x2), max(y1, y2)):
            return
        lu = layer.upper()
        is_wall = "WALL" in lu and "CURT" not in lu
        is_win = ("WINDOW" in lu or "CURT" in lu) and "TEXT" not in lu
        if not is_wall and not is_win:
            return
        if abs(y1 - y2) < 10.0 and abs(x1 - x2) >= 100.0:
            y_key = round((y1 + y2) / 2.0 / 5.0) * 5.0
            span = (min(x1, x2), max(x1, x2))
            if is_wall:
                h_wall_lines[y_key].append(span)
            else:
                h_win_lines[y_key].append(span)
        elif abs(x1 - x2) < 10.0 and abs(y1 - y2) >= 100.0:
            x_key = round((x1 + x2) / 2.0 / 5.0) * 5.0
            span = (min(y1, y2), max(y1, y2))
            if is_wall:
                v_wall_lines[x_key].append(span)
            else:
                v_win_lines[x_key].append(span)

    def _visit(ent: Any, depth: int = 0) -> None:
        et = ent.dxftype()
        if et == "INSERT":
            if ent.dxf.name in SKIP_BLOCKS or depth >= 3:
                return
            if depth == 0 and region_bbox is not None:
                ins = ent.dxf.insert
                lx, ly = ins.x - x0, ins.y - y0
                rx1, ry1, rx2, ry2 = region_bbox
                if lx < rx1 - 120000 or lx > rx2 + 120000 or ly < ry1 - 120000 or ly > ry2 + 120000:
                    return
            # Check if this INSERT itself is a column block on a COL layer
            if "COL" in getattr(ent.dxf, "layer", "").upper():
                xs, ys = [], []
                try:
                    for ve in ent.virtual_entities():
                        if ve.dxftype() == "LINE":
                            xs.extend([ve.dxf.start.x - x0, ve.dxf.end.x - x0])
                            ys.extend([ve.dxf.start.y - y0, ve.dxf.end.y - y0])
                        elif ve.dxftype() == "LWPOLYLINE":
                            for p in ve.get_points("xy"):
                                xs.append(p[0] - x0)
                                ys.append(p[1] - y0)
                except Exception:
                    pass
                if xs:
                    minx, maxx, miny, maxy = min(xs), max(xs), min(ys), max(ys)
                    if _in_region(minx, miny, maxx, maxy) and 250.0 <= (maxx - minx) <= 1500.0 and 250.0 <= (maxy - miny) <= 1500.0:
                        raw_columns.append((minx, miny, maxx, maxy, ent.dxf.layer))
                        return
            try:
                for ve in ent.virtual_entities():
                    _visit(ve, depth + 1)
            except Exception:
                pass
            return

        layer = getattr(ent.dxf, "layer", "0")
        lu = layer.upper()

        if et == "LINE":
            _add_segment(ent.dxf.start.x - x0, ent.dxf.start.y - y0, ent.dxf.end.x - x0, ent.dxf.end.y - y0, layer)
        elif et == "LWPOLYLINE":
            pts = [(p[0] - x0, p[1] - y0) for p in ent.get_points("xy")]
            if len(pts) < 2:
                return
            xs = [p[0] for p in pts]
            ys = [p[1] for p in pts]
            if not _in_region(min(xs), min(ys), max(xs), max(ys)):
                return
            w, h = max(xs) - min(xs), max(ys) - min(ys)
            if ent.closed and len(pts) >= 4 and ("COL" in lu or layer == "0") and 250.0 <= w <= 1500.0 and 250.0 <= h <= 1500.0:
                raw_columns.append((min(xs), min(ys), max(xs), max(ys), layer))
                return
            n = len(pts)
            for i in range(n if ent.closed else n - 1):
                p1, p2 = pts[i], pts[(i + 1) % n]
                _add_segment(p1[0], p1[1], p2[0], p2[1], layer)
        elif et in ("SOLID", "3DFACE"):
            try:
                pts = [(p.x - x0, p.y - y0) for p in (ent.dxf.vtx0, ent.dxf.vtx1, ent.dxf.vtx2, ent.dxf.vtx3)]
            except Exception:
                return
            xs = [p[0] for p in pts]
            ys = [p[1] for p in pts]
            w, h = max(xs) - min(xs), max(ys) - min(ys)
            if _in_region(min(xs), min(ys), max(xs), max(ys)) and 250.0 <= w <= 1500.0 and 250.0 <= h <= 1500.0:
                raw_columns.append((min(xs), min(ys), max(xs), max(ys), layer))
        elif et == "HATCH":
            try:
                for path in ent.paths:
                    pts = [(v[0] - x0, v[1] - y0) for v in getattr(path, "vertices", [])]
                    if len(pts) < 3:
                        continue
                    xs = [p[0] for p in pts]
                    ys = [p[1] for p in pts]
                    w, h = max(xs) - min(xs), max(ys) - min(ys)
                    if _in_region(min(xs), min(ys), max(xs), max(ys)) and 250.0 <= w <= 1500.0 and 250.0 <= h <= 1500.0:
                        raw_columns.append((min(xs), min(ys), max(xs), max(ys), layer))
            except Exception:
                pass

    for e in doc.modelspace():
        _visit(e, 0)

    columns = _dedup_boxes(raw_columns)
    h_walls = _pair_parallel_wall_lines(h_wall_lines)
    v_walls = _pair_parallel_wall_lines(v_wall_lines)

    elements: list[dict[str, Any]] = []
    all_xs: list[float] = []
    all_ys: list[float] = []

    wall_h = max(floor_height_mm - slab_thickness_mm, 500.0)

    # 1. Columns
    for idx, (x1, y1, x2, y2, layer) in enumerate(columns, start=1):
        all_xs.extend([x1, x2])
        all_ys.extend([y1, y2])
        elements.append(
            {
                "element_id": f"{level}_col_{idx:03d}",
                "category": "column",
                "level": level,
                "tag": "CAD2SU_Column",
                "position": {"x_mm": x1, "y_mm": y1, "z_mm": round(z_base_mm, 1)},
                "parameters": {
                    "width_mm": round(x2 - x1, 1),
                    "depth_mm": round(y2 - y1, 1),
                    "height_mm": round(wall_h, 1),
                    "color_hex": "#B5B2AC",
                    "opacity": 1.0,
                },
                "rotation_deg": 0.0,
                "source_refs": [{"file": str(src), "view_id": level, "layer": layer, "entity_handles": [f"AUTO_COL_{idx:03d}"], "note": "自动提取闭合柱框"}],
                "confidence": 0.92,
                "status": "ready",
                "issues": [],
            }
        )

    # 2. Horizontal Walls
    for idx, (y1, y2, x1, x2) in enumerate(h_walls, start=1):
        all_xs.extend([x1, x2])
        all_ys.extend([y1, y2])
        elements.append(
            {
                "element_id": f"{level}_wall_H_{idx:03d}",
                "category": "wall",
                "level": level,
                "tag": "CAD2SU_Wall",
                "position": {"x_mm": x1, "y_mm": y1, "z_mm": round(z_base_mm, 1)},
                "parameters": {
                    "length_mm": round(x2 - x1, 1),
                    "thickness_mm": round(y2 - y1, 1),
                    "height_mm": round(wall_h, 1),
                    "color_hex": "#EAE6DF",
                    "opacity": 1.0,
                },
                "rotation_deg": 0.0,
                "source_refs": [{"file": str(src), "view_id": level, "layer": "A-WALL", "entity_handles": [f"AUTO_WH_{idx:03d}"], "note": "自动双线配对横墙"}],
                "confidence": 0.90,
                "status": "ready",
                "issues": [],
            }
        )

    # 3. Vertical Walls
    for idx, (x1, x2, y1, y2) in enumerate(v_walls, start=1):
        all_xs.extend([x1, x2])
        all_ys.extend([y1, y2])
        elements.append(
            {
                "element_id": f"{level}_wall_V_{idx:03d}",
                "category": "wall",
                "level": level,
                "tag": "CAD2SU_Wall",
                "position": {"x_mm": x1, "y_mm": y1, "z_mm": round(z_base_mm, 1)},
                "parameters": {
                    "length_mm": round(x2 - x1, 1),
                    "thickness_mm": round(y2 - y1, 1),
                    "height_mm": round(wall_h, 1),
                    "color_hex": "#EAE6DF",
                    "opacity": 1.0,
                },
                "rotation_deg": 0.0,
                "source_refs": [{"file": str(src), "view_id": level, "layer": "A-WALL", "entity_handles": [f"AUTO_WV_{idx:03d}"], "note": "自动双线配对竖墙"}],
                "confidence": 0.90,
                "status": "ready",
                "issues": [],
            }
        )

    # 4. Windows (paired window lines, min span 500mm)
    h_wins = _pair_parallel_wall_lines(h_win_lines, min_thick=30.0, max_thick=400.0, min_overlap=500.0)
    v_wins = _pair_parallel_wall_lines(v_win_lines, min_thick=30.0, max_thick=400.0, min_overlap=500.0)
    win_idx = 1
    win_h_clamped = min(window_height_mm, max(wall_h - window_sill_mm, 500.0))
    for y1, y2, x1, x2 in h_wins:
        elements.append(
            {
                "element_id": f"{level}_win_{win_idx:03d}",
                "category": "window",
                "level": level,
                "tag": "CAD2SU_Window",
                "position": {"x_mm": x1, "y_mm": y1, "z_mm": round(z_base_mm + window_sill_mm, 1)},
                "parameters": {
                    "width_mm": round(x2 - x1, 1),
                    "depth_mm": max(round(y2 - y1, 1), 80.0),
                    "height_mm": round(win_h_clamped, 1),
                    "color_hex": "#7FB6D4",
                    "opacity": 0.38,
                    "frame_detail": {"frame_width_mm": 60.0, "mullion_width_mm": 50.0, "frame_color_hex": "#2E343B"},
                },
                "rotation_deg": 0.0,
                "source_refs": [{"file": str(src), "view_id": level, "layer": "A-WINDOW", "entity_handles": [f"AUTO_WIN_{win_idx:03d}"], "note": "自动提取窗洞"}],
                "confidence": 0.85,
                "status": "ready",
                "issues": [],
            }
        )
        win_idx += 1
    for x1, x2, y1, y2 in v_wins:
        elements.append(
            {
                "element_id": f"{level}_win_{win_idx:03d}",
                "category": "window",
                "level": level,
                "tag": "CAD2SU_Window",
                "position": {"x_mm": x1, "y_mm": y1, "z_mm": round(z_base_mm + window_sill_mm, 1)},
                "parameters": {
                    "width_mm": max(round(x2 - x1, 1), 80.0),
                    "depth_mm": round(y2 - y1, 1),
                    "height_mm": round(win_h_clamped, 1),
                    "color_hex": "#7FB6D4",
                    "opacity": 0.38,
                    "frame_detail": {"frame_width_mm": 60.0, "mullion_width_mm": 50.0, "frame_color_hex": "#2E343B"},
                },
                "rotation_deg": 0.0,
                "source_refs": [{"file": str(src), "view_id": level, "layer": "A-WINDOW", "entity_handles": [f"AUTO_WIN_{win_idx:03d}"], "note": "自动提取窗洞"}],
                "confidence": 0.85,
                "status": "ready",
                "issues": [],
            }
        )
        win_idx += 1

    # 5. Floor Slab Envelope
    if all_xs and all_ys:
        sx1, sx2 = round(min(all_xs), 1), round(max(all_xs), 1)
        sy1, sy2 = round(min(all_ys), 1), round(max(all_ys), 1)
        elements.insert(
            0,
            {
                "element_id": f"{level}_slab_base",
                "category": "slab",
                "level": level,
                "tag": "CAD2SU_Slab",
                "position": {"x_mm": sx1, "y_mm": sy1, "z_mm": round(z_base_mm - slab_thickness_mm, 1)},
                "parameters": {
                    "width_mm": round(sx2 - sx1, 1),
                    "depth_mm": round(sy2 - sy1, 1),
                    "thickness_mm": round(slab_thickness_mm, 1),
                    "color_hex": "#C8C6C2",
                    "opacity": 1.0,
                },
                "rotation_deg": 0.0,
                "source_refs": [{"file": str(src), "view_id": level, "layer": "A-WALL", "entity_handles": ["AUTO_SLAB"], "note": "按墙柱外包络自动生成楼板"}],
                "confidence": 0.85,
                "status": "ready",
                "issues": [],
            },
        )

    manifest = {
        "project_id": pid,
        "units": "mm",
        "views": [{"view_id": level, "type": "plan", "source_file": str(src)}],
        "global_issues": [
            f"自动提取参数：level={level}, z_base={z_base_mm}mm, floor_height={floor_height_mm}mm, window_sill={window_sill_mm}mm, window_height={window_height_mm}mm（如立面/剖面有不同层高或窗高，请在建模前核对调整）。"
        ],
        "elements": elements,
    }

    audit_rep = None
    if run_audit_2d:
        audit_rep = audit_manifest_against_dxf_2d(
            src,
            manifest,
            x0=x0,
            y0=y0,
            z_slice_mm=z_base_mm + min(1500.0, wall_h / 2.0),
            region_bbox=region_bbox,
            svg_out_path=svg_out_path,
        )

    return {
        "manifest": manifest,
        "extraction_stats": {
            "columns": len(columns),
            "horizontal_walls": len(h_walls),
            "vertical_walls": len(v_walls),
            "windows": win_idx - 1,
            "total_elements": len(elements),
        },
        "audit_2d": audit_rep,
    }
