"""Pre-model 2D overlay auditor: compares Building Information Manifest against raw CAD DXF geometry.

Catches BOTH failure modes before SketchUp modeling:
1. Omissions (CAD walls/columns/short piers >= 100mm that are NOT covered by the manifest).
2. Phantoms / misplacements (manifest walls/columns that have little or no supporting CAD geometry).
Generates a structured JSON audit report and a zoomable color-coded SVG overlay map.
"""

from __future__ import annotations

import html
import json
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

import ezdxf

from cad2su.cad.dxf_inspector import _safe_dimstyle_loader

SKIP_BLOCKS = {"A1图签", "会签栏", "地上平面图例", "索引图(单体)", "1#地块首层场地BASE", "建筑签名"}


@dataclass
class Seg2D:
    x1: float
    y1: float
    x2: float
    y2: float
    layer: str
    kind: str  # "wall" | "column" | "window"

    @property
    def length(self) -> float:
        return math.hypot(self.x2 - self.x1, self.y2 - self.y1)


def _point_in_box(px: float, py: float, box: tuple[float, float, float, float], tol: float) -> bool:
    return (box[0] - tol) <= px <= (box[2] + tol) and (box[1] - tol) <= py <= (box[3] + tol)


def _point_to_seg_dist(px: float, py: float, s: Seg2D) -> float:
    dx, dy = s.x2 - s.x1, s.y2 - s.y1
    l2 = dx * dx + dy * dy
    if l2 < 1e-9:
        return math.hypot(px - s.x1, py - s.y1)
    t = max(0.0, min(1.0, ((px - s.x1) * dx + (py - s.y1) * dy) / l2))
    proj_x = s.x1 + t * dx
    proj_y = s.y1 + t * dy
    return math.hypot(px - proj_x, py - proj_y)


def _extract_cad_segments(
    dxf_path: str | Path,
    *,
    x0: float = 0.0,
    y0: float = 0.0,
    region_bbox: Optional[tuple[float, float, float, float]] = None,
    min_seg_len_mm: float = 100.0,
    include_windows: bool = True,
) -> list[Seg2D]:
    """
    Extract architectural wall, column (including 0-layer closed column boxes 300..1200mm),
    and optional window segments in unified local coordinates (x - x0, y - y0).
    """
    warnings_tmp: list[dict[str, Any]] = []
    with _safe_dimstyle_loader(warnings_tmp):
        doc = ezdxf.readfile(str(dxf_path))

    msp = doc.modelspace()
    segs: list[Seg2D] = []

    def _in_region(x1: float, y1: float, x2: float, y2: float) -> bool:
        if region_bbox is None:
            return True
        rx1, ry1, rx2, ry2 = region_bbox
        return not (max(x1, x2) < rx1 or min(x1, x2) > rx2 or max(y1, y2) < ry1 or min(y1, y2) > ry2)

    def _classify_layer(layer: str) -> Optional[str]:
        lu = layer.upper()
        if "WALL" in lu:
            return "wall"
        if "COL" in lu:
            return "column"
        if include_windows and ("WINDOW" in lu or "CURT" in lu):
            # exclude text/annotation layers like A-WINDOW-TEXT
            if "TEXT" not in lu:
                return "window"
        return None

    def _process_entity(ent: Any, depth: int = 0) -> None:
        et = ent.dxftype()
        if et == "INSERT":
            if ent.dxf.name in SKIP_BLOCKS or depth >= 3:
                return
            # Quick spatial reject for top-level inserts far outside region
            if depth == 0 and region_bbox is not None:
                ins = ent.dxf.insert
                lx, ly = ins.x - x0, ins.y - y0
                rx1, ry1, rx2, ry2 = region_bbox
                if lx < rx1 - 120000 or lx > rx2 + 120000 or ly < ry1 - 120000 or ly > ry2 + 120000:
                    return
            try:
                for ve in ent.virtual_entities():
                    _process_entity(ve, depth + 1)
            except Exception:
                pass
            return

        layer = getattr(ent.dxf, "layer", "0")
        kind = _classify_layer(layer)

        if et == "LINE":
            if kind is None:
                return
            x1, y1 = ent.dxf.start.x - x0, ent.dxf.start.y - y0
            x2, y2 = ent.dxf.end.x - x0, ent.dxf.end.y - y0
            if not _in_region(x1, y1, x2, y2):
                return
            if math.hypot(x2 - x1, y2 - y1) >= min_seg_len_mm:
                segs.append(Seg2D(round(x1, 1), round(y1, 1), round(x2, 1), round(y2, 1), layer, kind))

        elif et == "LWPOLYLINE":
            pts = [(p[0] - x0, p[1] - y0) for p in ent.get_points("xy")]
            if len(pts) < 2:
                return
            xs = [p[0] for p in pts]
            ys = [p[1] for p in pts]
            if not _in_region(min(xs), min(ys), max(xs), max(ys)):
                return

            # Catch closed embedded columns drawn on layer "0" (300..1200mm rectangular boxes)!
            if kind is None and layer == "0" and ent.closed and len(pts) >= 4:
                w, h = max(xs) - min(xs), max(ys) - min(ys)
                if 300.0 <= w <= 1200.0 and 300.0 <= h <= 1200.0:
                    kind = "column"

            if kind is None:
                return

            n = len(pts)
            pair_count = n if ent.closed else (n - 1)
            for i in range(pair_count):
                p1 = pts[i]
                p2 = pts[(i + 1) % n]
                if math.hypot(p2[0] - p1[0], p2[1] - p1[1]) >= min_seg_len_mm:
                    segs.append(Seg2D(round(p1[0], 1), round(p1[1], 1), round(p2[0], 1), round(p2[1], 1), layer, kind))

        elif et in ("SOLID", "3DFACE"):
            # Columns and shear-wall fills are often represented as SOLID or 3DFACE quads
            try:
                raw_pts = [ent.dxf.vtx0, ent.dxf.vtx1, ent.dxf.vtx2, ent.dxf.vtx3]
                pts = [(p.x - x0, p.y - y0) for p in raw_pts]
            except Exception:
                return
            xs = [p[0] for p in pts]
            ys = [p[1] for p in pts]
            if not _in_region(min(xs), min(ys), max(xs), max(ys)):
                return
            w, h = max(xs) - min(xs), max(ys) - min(ys)
            eff_kind = kind
            if eff_kind is None and 250.0 <= w <= 1500.0 and 250.0 <= h <= 1500.0:
                eff_kind = "column"
            if eff_kind is None:
                return
            # Emit bounding rectangle edges (avoids diagonal/bowtie vertex order issues in SOLID)
            rx1, ry1, rx2, ry2 = round(min(xs), 1), round(min(ys), 1), round(max(xs), 1), round(max(ys), 1)
            for a, b in [((rx1, ry1), (rx2, ry1)), ((rx2, ry1), (rx2, ry2)), ((rx2, ry2), (rx1, ry2)), ((rx1, ry2), (rx1, ry1))]:
                if math.hypot(b[0] - a[0], b[1] - a[1]) >= min_seg_len_mm:
                    segs.append(Seg2D(a[0], a[1], b[0], b[1], layer, eff_kind))

        elif et == "HATCH":
            # Extract polyline/edge boundary paths of column/wall hatches
            eff_kind = kind
            if eff_kind is None and ("HATCH" in layer.upper() or layer == "0" or "COL" in layer.upper()):
                eff_kind = "column"
            if eff_kind is None:
                return
            try:
                for path in ent.paths:
                    pts: list[tuple[float, float]] = []
                    if hasattr(path, "vertices"):
                        pts = [(v[0] - x0, v[1] - y0) for v in path.vertices]
                    elif hasattr(path, "edges"):
                        for edge in path.edges:
                            if hasattr(edge, "start") and hasattr(edge, "end"):
                                pts.append((edge.start[0] - x0, edge.start[1] - y0))
                                pts.append((edge.end[0] - x0, edge.end[1] - y0))
                    if len(pts) < 3:
                        continue
                    xs = [p[0] for p in pts]
                    ys = [p[1] for p in pts]
                    if not _in_region(min(xs), min(ys), max(xs), max(ys)):
                        continue
                    w, h = max(xs) - min(xs), max(ys) - min(ys)
                    # If generic HATCH layer, only accept column-sized boxes (300..1500mm) so floor hatches aren't treated as walls
                    if kind is None and not (300.0 <= w <= 1500.0 and 300.0 <= h <= 1500.0):
                        continue
                    rx1, ry1, rx2, ry2 = round(min(xs), 1), round(min(ys), 1), round(max(xs), 1), round(max(ys), 1)
                    for a, b in [((rx1, ry1), (rx2, ry1)), ((rx2, ry1), (rx2, ry2)), ((rx2, ry2), (rx1, ry2)), ((rx1, ry2), (rx1, ry1))]:
                        if math.hypot(b[0] - a[0], b[1] - a[1]) >= min_seg_len_mm:
                            segs.append(Seg2D(a[0], a[1], b[0], b[1], layer, eff_kind))
            except Exception:
                pass

    for e in msp:
        _process_entity(e, 0)
    return segs


def _manifest_element_box_2d(el: dict[str, Any]) -> tuple[float, float, float, float, float, float]:
    """Return (x1, y1, x2, y2, z1, z2) in mm for a manifest element."""
    pos = el.get("position", {})
    p = el.get("parameters", {})
    cat = el.get("category", "")
    x = float(pos.get("x_mm", 0.0))
    y = float(pos.get("y_mm", 0.0))
    z = float(pos.get("z_mm", 0.0))

    if cat == "wall":
        dx = float(p.get("length_mm", 0.0))
        dy = float(p.get("thickness_mm", 0.0))
        dz = float(p.get("height_mm", 0.0))
    elif cat in ("slab", "roof"):
        dx = float(p.get("width_mm", 0.0))
        dy = float(p.get("depth_mm", 0.0))
        dz = float(p.get("thickness_mm", 0.0))
    else:
        dx = float(p.get("width_mm", p.get("length_mm", 0.0)))
        dy = float(p.get("depth_mm", p.get("thickness_mm", 0.0)))
        dz = float(p.get("height_mm", p.get("thickness_mm", 0.0)))
    return (x, y, x + dx, y + dy, z, z + dz)


def audit_manifest_against_dxf_2d(
    dxf_path: str | Path,
    manifest: dict[str, Any],
    *,
    x0: float = 0.0,
    y0: float = 0.0,
    z_slice_mm: float = 1500.0,
    region_bbox: Optional[tuple[float, float, float, float]] = None,
    tolerance_mm: float = 140.0,
    min_seg_len_mm: float = 100.0,
    svg_out_path: Optional[str | Path] = None,
) -> dict[str, Any]:
    """
    Compare manifest walls/columns/windows active at `z_slice_mm` against raw CAD DXF geometry.
    Returns omission coverage ratio, uncovered CAD clusters, phantom manifest elements, and optional SVG overlay.
    """
    cad_segs = _extract_cad_segments(
        dxf_path,
        x0=x0,
        y0=y0,
        region_bbox=region_bbox,
        min_seg_len_mm=min_seg_len_mm,
        include_windows=True,
    )

    # Filter manifest elements active at z_slice_mm and inside region_bbox
    active_boxes: list[dict[str, Any]] = []
    for el in manifest.get("elements", []):
        if el.get("status", "ready") != "ready":
            continue
        cat = el.get("category", "")
        if cat not in ("wall", "column", "window"):
            continue
        x1, y1, x2, y2, z1, z2 = _manifest_element_box_2d(el)
        if not (z1 <= z_slice_mm <= z2):
            continue
        if region_bbox is not None:
            rx1, ry1, rx2, ry2 = region_bbox
            if x2 < rx1 or x1 > rx2 or y2 < ry1 or y1 > ry2:
                continue
        active_boxes.append(
            {
                "element_id": el["element_id"],
                "category": cat,
                "tag": el.get("tag", ""),
                "box": (x1, y1, x2, y2),
            }
        )

    # 1. Omission check: sample every CAD wall/column segment along its length
    total_cad_len = 0.0
    covered_cad_len = 0.0
    uncovered_segs: list[Seg2D] = []
    covered_segs: list[Seg2D] = []

    for seg in cad_segs:
        seg_len = seg.length
        if seg.kind in ("wall", "column"):
            total_cad_len += seg_len
        n_samples = max(2, int(seg_len / 120.0) + 1)
        hits = 0
        for i in range(n_samples):
            t = i / (n_samples - 1)
            px = seg.x1 + t * (seg.x2 - seg.x1)
            py = seg.y1 + t * (seg.y2 - seg.y1)
            if any(_point_in_box(px, py, m["box"], tolerance_mm) for m in active_boxes):
                hits += 1
        frac = hits / n_samples
        if seg.kind in ("wall", "column"):
            covered_cad_len += seg_len * frac
        if frac >= 0.7:
            covered_segs.append(seg)
        else:
            uncovered_segs.append(seg)

    # Cluster uncovered CAD wall/column segments into readable hotspots
    hotspots: list[dict[str, Any]] = []
    for s in uncovered_segs:
        if s.kind not in ("wall", "column"):
            continue
        sb = [min(s.x1, s.x2), min(s.y1, s.y2), max(s.x1, s.x2), max(s.y1, s.y2)]
        merged = [
            i
            for i, h in enumerate(hotspots)
            if not (h["bbox"][2] + 400 < sb[0] or sb[2] + 400 < h["bbox"][0] or h["bbox"][3] + 400 < sb[1] or sb[3] + 400 < h["bbox"][1])
        ]
        if not merged:
            hotspots.append({"bbox": sb, "seg_count": 1, "total_len_mm": s.length, "layers": {s.layer}, "kinds": {s.kind}})
        else:
            p = hotspots[merged[0]]
            p["bbox"] = [min(p["bbox"][0], sb[0]), min(p["bbox"][1], sb[1]), max(p["bbox"][2], sb[2]), max(p["bbox"][3], sb[3])]
            p["seg_count"] += 1
            p["total_len_mm"] += s.length
            p["layers"].add(s.layer)
            p["kinds"].add(s.kind)
            for idx in reversed(merged[1:]):
                o = hotspots.pop(idx)
                p["bbox"] = [min(p["bbox"][0], o["bbox"][0]), min(p["bbox"][1], o["bbox"][1]), max(p["bbox"][2], o["bbox"][2]), max(p["bbox"][3], o["bbox"][3])]
                p["seg_count"] += o["seg_count"]
                p["total_len_mm"] += o["total_len_mm"]
                p["layers"] |= o["layers"]
                p["kinds"] |= o["kinds"]

    hotspot_out = []
    for h in sorted(hotspots, key=lambda r: -r["total_len_mm"]):
        hotspot_out.append(
            {
                "bbox_mm": [round(v, 1) for v in h["bbox"]],
                "seg_count": h["seg_count"],
                "uncovered_length_mm": round(h["total_len_mm"], 1),
                "kinds": sorted(h["kinds"]),
                "layers": sorted(h["layers"])[:5],
            }
        )

    # 2. Phantom check: verify each manifest wall/column has nearby CAD segments along its perimeter
    phantom_elements: list[dict[str, Any]] = []
    verified_elements: list[dict[str, Any]] = []
    for m in active_boxes:
        if m["category"] not in ("wall", "column"):
            verified_elements.append(m)
            continue
        x1, y1, x2, y2 = m["box"]
        # Sample 8 perimeter points (4 corners + 4 edge midpoints)
        pts = [
            (x1, y1),
            (x2, y1),
            (x2, y2),
            (x1, y2),
            ((x1 + x2) / 2, y1),
            ((x1 + x2) / 2, y2),
            (x1, (y1 + y2) / 2),
            (x2, (y1 + y2) / 2),
        ]
        # Pre-filter nearby CAD segs for speed
        near_segs = [
            s
            for s in cad_segs
            if not (max(s.x1, s.x2) < x1 - tolerance_mm * 2 or min(s.x1, s.x2) > x2 + tolerance_mm * 2 or max(s.y1, s.y2) < y1 - tolerance_mm * 2 or min(s.y1, s.y2) > y2 + tolerance_mm * 2)
        ]
        supported = 0
        for px, py in pts:
            if any(_point_to_seg_dist(px, py, s) <= tolerance_mm for s in near_segs):
                supported += 1
        support_ratio = supported / len(pts)
        if support_ratio < 0.25:
            phantom_elements.append(
                {
                    "element_id": m["element_id"],
                    "category": m["category"],
                    "bbox_mm": [round(x1, 1), round(y1, 1), round(x2, 1), round(y2, 1)],
                    "cad_support_ratio": round(support_ratio, 2),
                }
            )
        else:
            verified_elements.append(m)

    coverage_ratio = round(covered_cad_len / total_cad_len, 4) if total_cad_len > 0 else 1.0
    passed = coverage_ratio >= 0.90 and len(phantom_elements) == 0

    svg_file_str = None
    if svg_out_path is not None:
        svg_file_str = _write_overlay_svg(
            Path(svg_out_path),
            covered_segs=covered_segs,
            uncovered_segs=uncovered_segs,
            verified_elements=verified_elements,
            phantom_elements=phantom_elements,
            coverage_ratio=coverage_ratio,
            z_slice_mm=z_slice_mm,
        )

    return {
        "dxf_file": str(Path(dxf_path).resolve()),
        "project_id": manifest.get("project_id"),
        "z_slice_mm": z_slice_mm,
        "region_bbox_mm": list(region_bbox) if region_bbox else None,
        "passed": passed,
        "cad_wall_col_coverage_ratio": coverage_ratio,
        "cad_segment_count": len(cad_segs),
        "manifest_active_element_count": len(active_boxes),
        "uncovered_hotspot_count": len(hotspot_out),
        "uncovered_hotspots": hotspot_out[:25],
        "phantom_element_count": len(phantom_elements),
        "phantom_elements": phantom_elements,
        "overlay_svg": svg_file_str,
    }


def _write_overlay_svg(
    out_path: Path,
    *,
    covered_segs: list[Seg2D],
    uncovered_segs: list[Seg2D],
    verified_elements: list[dict[str, Any]],
    phantom_elements: list[dict[str, Any]],
    coverage_ratio: float,
    z_slice_mm: float,
) -> str:
    """Write a crisp zoomable SVG overlay comparing raw CAD vs manifest elements."""
    xs: list[float] = []
    ys: list[float] = []
    for s in covered_segs + uncovered_segs:
        xs.extend([s.x1, s.x2])
        ys.extend([s.y1, s.y2])
    for m in verified_elements:
        b = m["box"]
        xs.extend([b[0], b[2]])
        ys.extend([b[1], b[3]])
    for p in phantom_elements:
        b = p["bbox_mm"]
        xs.extend([b[0], b[2]])
        ys.extend([b[1], b[3]])

    if not xs:
        xs, ys = [0.0, 1000.0], [0.0, 1000.0]

    min_x, max_x = min(xs) - 800.0, max(xs) + 800.0
    min_y, max_y = min(ys) - 800.0, max(ys) + 800.0
    span_x = max(max_x - min_x, 1000.0)
    span_y = max(max_y - min_y, 1000.0)

    # Flip Y for SVG screen coordinates so North (+Y) is UP
    def sy(y: float) -> float:
        return max_y - y

    sw_thin = max(span_x, span_y) * 0.0012
    sw_bold = max(span_x, span_y) * 0.0028

    lines = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{min_x:.1f} 0 {span_x:.1f} {span_y:.1f}" '
        f'style="background:#0F172A; font-family: sans-serif;">',
        f"<title>CAD2SU 2D Audit (Z={z_slice_mm}mm, Coverage={coverage_ratio*100:.1f}%, Phantoms={len(phantom_elements)})</title>",
        '  <g id="manifest-verified">',
    ]
    for m in verified_elements:
        x1, y1, x2, y2 = m["box"]
        eid = html.escape(m["element_id"])
        fill = "#10B981" if m["category"] != "window" else "#38BDF8"
        lines.append(
            f'    <rect x="{x1:.1f}" y="{sy(y2):.1f}" width="{x2-x1:.1f}" height="{y2-y1:.1f}" '
            f'fill="{fill}" fill-opacity="0.28" stroke="{fill}" stroke-width="{sw_thin:.1f}"><title>{eid} ({m["category"]})</title></rect>'
        )
    lines.append("  </g>")

    lines.append('  <g id="manifest-phantoms">')
    for p in phantom_elements:
        x1, y1, x2, y2 = p["bbox_mm"]
        eid = html.escape(p["element_id"])
        lines.append(
            f'    <rect x="{x1:.1f}" y="{sy(y2):.1f}" width="{x2-x1:.1f}" height="{y2-y1:.1f}" '
            f'fill="#F59E0B" fill-opacity="0.45" stroke="#F59E0B" stroke-width="{sw_bold:.1f}" stroke-dasharray="{sw_bold*3:.1f}">'
            f"<title>PHANTOM: {eid} (support={p['cad_support_ratio']})</title></rect>"
        )
    lines.append("  </g>")

    lines.append('  <g id="cad-covered">')
    for s in covered_segs:
        lines.append(
            f'    <line x1="{s.x1:.1f}" y1="{sy(s.y1):.1f}" x2="{s.x2:.1f}" y2="{sy(s.y2):.1f}" '
            f'stroke="#60A5FA" stroke-width="{sw_thin:.1f}" stroke-opacity="0.75"/>'
        )
    lines.append("  </g>")

    lines.append('  <g id="cad-uncovered-omissions">')
    for s in uncovered_segs:
        if s.kind not in ("wall", "column"):
            continue
        lbl = html.escape(f"UNCOVERED {s.kind} [{s.layer}] ({s.x1},{s.y1})->({s.x2},{s.y2})")
        lines.append(
            f'    <line x1="{s.x1:.1f}" y1="{sy(s.y1):.1f}" x2="{s.x2:.1f}" y2="{sy(s.y2):.1f}" '
            f'stroke="#EF4444" stroke-width="{sw_bold:.1f}"><title>{lbl}</title></line>'
        )
    lines.append("  </g>")
    lines.append("</svg>")

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(lines), encoding="utf-8")
    return str(out_path.resolve())
