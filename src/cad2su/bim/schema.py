"""Standard Building Information Manifest schema matching Section 7 of the handoff spec."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

VALID_CATEGORIES = {
    "axis",
    "level",
    "wall",
    "slab",
    "column",
    "beam",
    "door",
    "window",
    "opening",
    "roof",
    "stair",
    "railing",
    "detail",
    "annotation",
    "test_box",
}

VALID_STATUSES = {"ready", "needs_confirmation", "conflict", "non_geometric", "deferred"}


@dataclass
class SourceRef:
    file: str
    view_id: str
    layer: str
    entity_handles: list[str]
    note: str = ""


@dataclass
class BuildingElement:
    element_id: str
    category: str
    level: str
    parameters: dict[str, Any]
    position: dict[str, float]  # x_mm, y_mm, z_mm
    source_refs: list[SourceRef]
    confidence: float = 1.0
    status: str = "ready"
    issues: list[str] = field(default_factory=list)
    tag: str = ""
    rotation_deg: float = 0.0


@dataclass
class BuildingManifest:
    project_id: str
    units: str = "mm"
    views: list[dict[str, Any]] = field(default_factory=list)
    elements: list[BuildingElement] = field(default_factory=list)
    global_issues: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def validate_manifest(data: dict[str, Any]) -> dict[str, Any]:
    """
    Validate a Building Information Manifest dict before allowing SketchUp modeling.
    Blocks modeling if critical conflicts or missing traceability exist.
    """
    errors: list[str] = []
    warnings: list[str] = []
    seen_ids: set[str] = set()

    if not data.get("project_id"):
        errors.append("Missing required field: project_id")
    if data.get("units") != "mm":
        warnings.append(f"units is '{data.get('units')}'; recommended internal standard is 'mm'.")

    elements = data.get("elements")
    if not isinstance(elements, list):
        errors.append("Field 'elements' must be a list.")
        return {"valid": False, "ready_for_modeling": False, "errors": errors, "warnings": warnings}

    ready_count = 0
    blocked_count = 0
    for idx, el in enumerate(elements):
        eid = el.get("element_id")
        if not eid:
            errors.append(f"Element #{idx} missing element_id.")
            continue
        if eid in seen_ids:
            errors.append(f"Duplicate element_id: {eid}")
        seen_ids.add(eid)

        cat = el.get("category")
        if cat not in VALID_CATEGORIES:
            warnings.append(f"{eid}: unrecognized category '{cat}'.")

        status = el.get("status", "ready")
        if status not in VALID_STATUSES:
            errors.append(f"{eid}: invalid status '{status}'.")
        elif status == "ready":
            ready_count += 1
        elif status in ("needs_confirmation", "conflict"):
            blocked_count += 1
            warnings.append(f"{eid}: status='{status}', issues={el.get('issues', [])}")

        pos = el.get("position", {})
        for axis in ("x_mm", "y_mm", "z_mm"):
            if axis not in pos:
                errors.append(f"{eid}: position missing '{axis}'.")

        srefs = el.get("source_refs")
        if not srefs:
            warnings.append(f"{eid}: missing source_refs (traceability requirement).")

        conf = float(el.get("confidence", 1.0))
        if conf < 0.7 and status == "ready":
            warnings.append(f"{eid}: confidence={conf} < 0.7 but marked 'ready'; consider 'needs_confirmation'.")

    valid = len(errors) == 0
    return {
        "valid": valid,
        "ready_for_modeling": valid and blocked_count == 0 and ready_count > 0,
        "element_total": len(elements),
        "ready_count": ready_count,
        "blocked_or_unconfirmed_count": blocked_count,
        "errors": errors,
        "warnings": warnings,
    }


def render_manifest_markdown(data: dict[str, Any]) -> str:
    """Render a human-checkable architectural element checklist before modeling."""
    v = validate_manifest(data)
    lines = [
        f"# 建筑信息建模清单：{data.get('project_id', 'unnamed')}",
        "",
        f"- **统一单位**：`{data.get('units', 'mm')}`",
        f"- **构件总数**：{v.get('element_total', 0)}（就绪：{v.get('ready_count', 0)}，待确认/冲突：{v.get('blocked_or_unconfirmed_count', 0)}）",
        f"- **允许自动建模**：`{v['ready_for_modeling']}`",
        "",
    ]

    if v["errors"]:
        lines.append("## 结构错误（必须修复）")
        lines.extend(f"- {e}" for e in v["errors"])
        lines.append("")

    if v["warnings"]:
        lines.append("## 待确认项与冲突（严禁由 AI 自行猜测）")
        lines.extend(f"- {w}" for w in v["warnings"])
        lines.append("")

    lines.extend(
        [
            "## 构件明细",
            "",
            "| element_id | 类别 | 楼层 | 位置 (mm) | 关键参数 | 置信度 | 状态 | 来源追溯 |",
            "| :--- | :--- | :--- | :--- | :--- | :---: | :--- | :--- |",
        ]
    )
    for el in data.get("elements", []):
        pos = el.get("position", {})
        pos_str = f"({pos.get('x_mm', 0)}, {pos.get('y_mm', 0)}, {pos.get('z_mm', 0)})"
        params_str = json.dumps(el.get("parameters", {}), ensure_ascii=False)
        refs = ", ".join(
            f"{Path(r.get('file', '')).name}:{r.get('layer', '')}#{','.join(r.get('entity_handles', []))}"
            for r in el.get("source_refs", [])
        )
        lines.append(
            f"| `{el.get('element_id')}` | {el.get('category')} | {el.get('level')} | {pos_str} | `{params_str}` | "
            f"{el.get('confidence', 1.0)} | `{el.get('status')}` | {refs or '无'} |"
        )
    return "\n".join(lines) + "\n"
