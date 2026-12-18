"""Spatial clustering and view classification (plan / elevation / section) for DXF files."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Optional

DEFAULT_VIEW_KEYWORDS = {
    "plan": ["平面", "一层", "二层", "标准层", "屋顶平面", "PLAN", "FLOOR"],
    "elevation": ["立面", "正立面", "背立面", "侧立面", "南立面", "北立面", "东立面", "西立面", "ELEVATION", "ELEV"],
    "section": ["剖面", "剖视", "大样", "详图", "SECTION", "SECT", "DETAIL"],
}


def _boxes_near(a: list[float], b: list[float], gap: float) -> bool:
    """Check if two 2D bounding boxes [minx, miny, maxx, maxy] are within `gap`."""
    return not (
        a[2] + gap < b[0]
        or b[2] + gap < a[0]
        or a[3] + gap < b[1]
        or b[3] + gap < a[1]
    )


def _merge_boxes(a: list[float], b: list[float]) -> list[float]:
    return [min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3])]


def _classify_texts(
    texts: list[str],
    filename: str,
    keywords: dict[str, list[str]],
) -> tuple[str, float, list[str]]:
    scores: dict[str, int] = {"plan": 0, "elevation": 0, "section": 0}
    evidence: list[str] = []

    for txt in texts:
        upper = txt.upper()
        for vtype, kws in keywords.items():
            for kw in kws:
                if kw.upper() in upper:
                    scores[vtype] += 2
                    evidence.append(f"text:{txt[:40]}")
                    break

    fn_upper = filename.upper()
    for vtype, kws in keywords.items():
        for kw in kws:
            if kw.upper() in fn_upper:
                scores[vtype] += 1
                evidence.append(f"filename:{filename}")
                break

    best_type = max(scores, key=lambda k: scores[k])
    best_score = scores[best_type]
    sorted_scores = sorted(scores.values(), reverse=True)
    if best_score == 0:
        return "unknown", 0.0, []
    if len(sorted_scores) > 1 and sorted_scores[0] == sorted_scores[1]:
        return "ambiguous", 0.3, evidence[:6]

    confidence = min(0.95, 0.55 + 0.15 * best_score)
    return best_type, round(confidence, 2), evidence[:6]


def analyze_views_from_inspection(
    inspection: dict[str, Any],
    *,
    cluster_gap_mm: Optional[float] = None,
    keywords: Optional[dict[str, list[str]]] = None,
) -> dict[str, Any]:
    """
    Detect whether a DXF contains a single view or multiple spatially separated views.
    Low-confidence or unknown views are explicitly flagged for user confirmation.
    """
    kw_map = keywords or DEFAULT_VIEW_KEYWORDS
    src_name = Path(inspection["source_file"]).name

    if inspection.get("status") != "ok":
        return {
            "source_file": inspection["source_file"],
            "status": inspection.get("status", "error"),
            "views": [],
            "needs_user_confirmation": True,
            "reason": "CAD file has not been successfully parsed into DXF entities yet.",
        }

    # Collect 2D bounding boxes from geometry + inserts
    boxes: list[tuple[list[float], str]] = []
    for rec in inspection["index"]["geometry"]:
        bb = rec.get("bbox")
        if bb and bb.get("min") and bb.get("max"):
            boxes.append(([bb["min"][0], bb["min"][1], bb["max"][0], bb["max"][1]], rec["handle"]))
    for rec in inspection["index"]["inserts"]:
        bb = rec.get("bbox")
        if bb and bb.get("min") and bb.get("max"):
            boxes.append(([bb["min"][0], bb["min"][1], bb["max"][0], bb["max"][1]], rec["handle"]))

    if not boxes:
        return {
            "source_file": inspection["source_file"],
            "status": "ok",
            "views": [],
            "needs_user_confirmation": True,
            "reason": "No bounded geometric entities found in modelspace.",
        }

    # Heuristic gap: if not provided, use 5% of overall span bounded to [1500, 12000]
    overall = [
        min(b[0][0] for b in boxes),
        min(b[0][1] for b in boxes),
        max(b[0][2] for b in boxes),
        max(b[0][3] for b in boxes),
    ]
    span = max(overall[2] - overall[0], overall[3] - overall[1], 1.0)
    gap = cluster_gap_mm if cluster_gap_mm is not None else max(1500.0, min(12000.0, span * 0.05))

    # Iterative bounding-box union clustering (deterministic, no extra dependencies)
    clusters: list[dict[str, Any]] = []
    for box, handle in boxes:
        merged_indices = [i for i, c in enumerate(clusters) if _boxes_near(c["bbox"], box, gap)]
        if not merged_indices:
            clusters.append({"bbox": list(box), "entity_count": 1, "sample_handles": [handle]})
        else:
            primary = clusters[merged_indices[0]]
            primary["bbox"] = _merge_boxes(primary["bbox"], box)
            primary["entity_count"] += 1
            if len(primary["sample_handles"]) < 10:
                primary["sample_handles"].append(handle)
            for idx in reversed(merged_indices[1:]):
                other = clusters.pop(idx)
                primary["bbox"] = _merge_boxes(primary["bbox"], other["bbox"])
                primary["entity_count"] += other["entity_count"]
                for h in other["sample_handles"]:
                    if len(primary["sample_handles"]) < 10:
                        primary["sample_handles"].append(h)

    # Sort clusters left-to-right, top-to-bottom
    clusters.sort(key=lambda c: (-round(c["bbox"][3], -3), round(c["bbox"][0], -3)))

    # Associate texts with nearest/enclosing cluster
    texts = inspection["index"]["texts"]
    views = []
    needs_confirm = False
    for idx, c in enumerate(clusters, start=1):
        bb = c["bbox"]
        pad = gap * 0.6
        matched_texts = []
        for t in texts:
            ins = t.get("insert")
            if not ins:
                continue
            if (bb[0] - pad) <= ins[0] <= (bb[2] + pad) and (bb[1] - pad) <= ins[1] <= (bb[3] + pad):
                if t.get("text"):
                    matched_texts.append(t["text"])

        vtype, conf, evidence = _classify_texts(matched_texts, src_name, kw_map)
        if conf < 0.7 or vtype in ("unknown", "ambiguous"):
            needs_confirm = True

        views.append(
            {
                "view_id": f"{vtype}_{idx:02d}" if vtype not in ("unknown", "ambiguous") else f"view_{idx:02d}",
                "type": vtype,
                "confidence": conf,
                "source_file": inspection["source_file"],
                "bbox_2d": {
                    "min": [round(bb[0], 2), round(bb[1], 2)],
                    "max": [round(bb[2], 2), round(bb[3], 2)],
                    "width": round(bb[2] - bb[0], 2),
                    "height": round(bb[3] - bb[1], 2),
                },
                "entity_count": c["entity_count"],
                "matched_text_preview": matched_texts[:15],
                "evidence": evidence,
                "needs_confirmation": conf < 0.7 or vtype in ("unknown", "ambiguous"),
            }
        )

    return {
        "source_file": inspection["source_file"],
        "status": "ok",
        "layout_mode": "single_file_multi_view" if len(views) > 1 else "single_view",
        "cluster_gap_used": round(gap, 2),
        "view_count": len(views),
        "views": views,
        "needs_user_confirmation": needs_confirm,
    }


def save_view_analysis(analysis: dict[str, Any], out_file: str | Path) -> str:
    path = Path(out_file)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(analysis, ensure_ascii=False, indent=2), encoding="utf-8")
    return str(path)
