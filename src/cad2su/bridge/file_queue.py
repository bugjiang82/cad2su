"""File-queue bridge for cross-version SketchUp 2022+ Ruby extension + model readback verifier."""

from __future__ import annotations

import json
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from cad2su.bim.schema import validate_manifest


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class SketchUpFileBridge:
    """Manages jobs/ and results/ JSON exchange with the SketchUp Ruby extension."""

    def __init__(self, workspace_root: str | Path) -> None:
        self.root = Path(workspace_root).resolve()
        self.jobs_dir = self.root / "jobs"
        self.results_dir = self.root / "results"
        self.reports_dir = self.root / "reports"
        self.logs_dir = self.root / "logs"
        for d in (self.jobs_dir, self.results_dir, self.reports_dir, self.logs_dir):
            d.mkdir(parents=True, exist_ok=True)

    def read_su_env(self) -> dict[str, Any]:
        """Read su_env.json written by the SketchUp Ruby bridge upon load/heartbeat."""
        env_file = self.results_dir / "su_env.json"
        if not env_file.is_file():
            return {
                "connected": False,
                "env_file": str(env_file),
                "message": (
                    "su_env.json not found yet. Install cad2su_bridge.rbz in SketchUp 2022+ "
                    "and set workspace folder to this directory."
                ),
            }
        data = json.loads(env_file.read_text(encoding="utf-8"))
        data["connected"] = True
        data["env_file"] = str(env_file)
        return data

    def submit_job(self, action: str, payload: dict[str, Any], job_id: Optional[str] = None) -> dict[str, Any]:
        """Write a deterministic job JSON atomically into jobs/ for the SU Ruby extension."""
        jid = job_id or f"job_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
        job = {
            "protocol_version": "1.0",
            "job_id": jid,
            "created_at": _utc_now(),
            "action": action,
            "units": "mm",
            "payload": payload,
        }
        tmp_path = self.jobs_dir / f".{jid}.tmp"
        final_path = self.jobs_dir / f"{jid}.json"
        tmp_path.write_text(json.dumps(job, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp_path.replace(final_path)
        return {"job_id": jid, "job_file": str(final_path), "action": action}

    def wait_for_result(self, job_id: str, timeout_sec: float = 20.0, poll_sec: float = 0.5) -> dict[str, Any]:
        """Poll results/<job_id>.result.json until SketchUp finishes or timeout expires."""
        res_file = self.results_dir / f"{job_id}.result.json"
        deadline = time.time() + timeout_sec
        while time.time() < deadline:
            if res_file.is_file():
                return json.loads(res_file.read_text(encoding="utf-8"))
            time.sleep(poll_sec)
        return {
            "job_id": job_id,
            "status": "pending_in_sketchup",
            "result_file": str(res_file),
            "message": (
                f"Timed out after {timeout_sec}s waiting for SketchUp to execute {job_id}. "
                "Ensure SketchUp is open with CAD2SU Bridge watcher enabled (or click 'Run Pending Jobs')."
            ),
        }

    def build_test_room_manifest(self) -> dict[str, Any]:
        """Minimal Phase 1 closed-loop test room manifest (4 walls + 1 floor slab, mm)."""
        return {
            "project_id": "phase1_test_room",
            "units": "mm",
            "views": [
                {"view_id": "synthetic_plan_01", "type": "plan", "source_file": "synthetic_test"},
            ],
            "elements": [
                {
                    "element_id": "slab_L1_01",
                    "category": "slab",
                    "level": "Level_1",
                    "tag": "CAD2SU_Slab",
                    "position": {"x_mm": 0, "y_mm": 0, "z_mm": -150},
                    "parameters": {"width_mm": 6000, "depth_mm": 4000, "thickness_mm": 150},
                    "source_refs": [
                        {
                            "file": "synthetic_test",
                            "view_id": "synthetic_plan_01",
                            "layer": "A-SLAB",
                            "entity_handles": ["TEST_SLAB_1"],
                            "note": "Phase 1 closed-loop test slab",
                        }
                    ],
                    "confidence": 1.0,
                    "status": "ready",
                    "issues": [],
                },
                {
                    "element_id": "wall_S_01",
                    "category": "wall",
                    "level": "Level_1",
                    "tag": "CAD2SU_Wall",
                    "position": {"x_mm": 0, "y_mm": 0, "z_mm": 0},
                    "parameters": {"length_mm": 6000, "thickness_mm": 200, "height_mm": 3000},
                    "rotation_deg": 0.0,
                    "source_refs": [
                        {
                            "file": "synthetic_test",
                            "view_id": "synthetic_plan_01",
                            "layer": "A-WALL",
                            "entity_handles": ["TEST_W1"],
                            "note": "South wall",
                        }
                    ],
                    "confidence": 1.0,
                    "status": "ready",
                    "issues": [],
                },
                {
                    "element_id": "wall_N_02",
                    "category": "wall",
                    "level": "Level_1",
                    "tag": "CAD2SU_Wall",
                    "position": {"x_mm": 0, "y_mm": 3800, "z_mm": 0},
                    "parameters": {"length_mm": 6000, "thickness_mm": 200, "height_mm": 3000},
                    "rotation_deg": 0.0,
                    "source_refs": [
                        {
                            "file": "synthetic_test",
                            "view_id": "synthetic_plan_01",
                            "layer": "A-WALL",
                            "entity_handles": ["TEST_W2"],
                            "note": "North wall",
                        }
                    ],
                    "confidence": 1.0,
                    "status": "ready",
                    "issues": [],
                },
                {
                    "element_id": "wall_W_03",
                    "category": "wall",
                    "level": "Level_1",
                    "tag": "CAD2SU_Wall",
                    "position": {"x_mm": 0, "y_mm": 200, "z_mm": 0},
                    "parameters": {"length_mm": 200, "thickness_mm": 3600, "height_mm": 3000},
                    "rotation_deg": 0.0,
                    "source_refs": [
                        {
                            "file": "synthetic_test",
                            "view_id": "synthetic_plan_01",
                            "layer": "A-WALL",
                            "entity_handles": ["TEST_W3"],
                            "note": "West wall",
                        }
                    ],
                    "confidence": 1.0,
                    "status": "ready",
                    "issues": [],
                },
                {
                    "element_id": "wall_E_04",
                    "category": "wall",
                    "level": "Level_1",
                    "tag": "CAD2SU_Wall",
                    "position": {"x_mm": 5800, "y_mm": 200, "z_mm": 0},
                    "parameters": {"length_mm": 200, "thickness_mm": 3600, "height_mm": 3000},
                    "rotation_deg": 0.0,
                    "source_refs": [
                        {
                            "file": "synthetic_test",
                            "view_id": "synthetic_plan_01",
                            "layer": "A-WALL",
                            "entity_handles": ["TEST_W4"],
                            "note": "East wall",
                        }
                    ],
                    "confidence": 1.0,
                    "status": "ready",
                    "issues": [],
                },
            ],
        }


def _expected_bbox_size(el: dict[str, Any]) -> tuple[float, float, float]:
    cat = el.get("category", "")
    p = el.get("parameters", {})
    if cat == "wall":
        return (
            float(p.get("length_mm", 0)),
            float(p.get("thickness_mm", 0)),
            float(p.get("height_mm", 0)),
        )
    if cat == "slab":
        return (
            float(p.get("width_mm", 0)),
            float(p.get("depth_mm", 0)),
            float(p.get("thickness_mm", 0)),
        )
    return (
        float(p.get("width_mm", p.get("length_mm", 0))),
        float(p.get("depth_mm", p.get("thickness_mm", 0))),
        float(p.get("height_mm", p.get("thickness_mm", 0))),
    )


def verify_readback_against_manifest(
    manifest: dict[str, Any],
    readback: dict[str, Any],
    *,
    pos_tol_mm: float = 2.0,
    size_tol_mm: float = 2.0,
) -> dict[str, Any]:
    """Compare expected Building Information Manifest against SketchUp readback JSON."""
    validation = validate_manifest(manifest)
    actual_by_id: dict[str, list[dict[str, Any]]] = {}
    for item in readback.get("elements", []):
        eid = item.get("element_id")
        if eid:
            actual_by_id.setdefault(eid, []).append(item)

    matched = []
    missing = []
    deviations = []
    duplicates = []
    non_geometric_or_pending = []

    manifest_ids = set()
    for el in manifest.get("elements", []):
        eid = el["element_id"]
        manifest_ids.add(eid)
        status = el.get("status", "ready")
        if status != "ready":
            non_geometric_or_pending.append({"element_id": eid, "status": status, "issues": el.get("issues", [])})
            continue

        found = actual_by_id.get(eid, [])
        if not found:
            missing.append({"element_id": eid, "category": el.get("category"), "source_refs": el.get("source_refs", [])})
            continue
        if len(found) > 1:
            duplicates.append({"element_id": eid, "count": len(found)})

        act = found[0]
        exp_pos = el.get("position", {})
        exp_min = [float(exp_pos.get("x_mm", 0)), float(exp_pos.get("y_mm", 0)), float(exp_pos.get("z_mm", 0))]
        exp_size = list(_expected_bbox_size(el))
        act_min = act.get("bbox_min_mm", [0, 0, 0])
        act_size = act.get("bbox_size_mm", [0, 0, 0])

        pos_diffs = [round(abs(act_min[i] - exp_min[i]), 3) for i in range(3)]
        size_diffs = [round(abs(act_size[i] - exp_size[i]), 3) for i in range(3)]

        if max(pos_diffs) > pos_tol_mm or max(size_diffs) > size_tol_mm:
            deviations.append(
                {
                    "element_id": eid,
                    "expected_min_mm": exp_min,
                    "actual_min_mm": act_min,
                    "pos_diff_mm": pos_diffs,
                    "expected_size_mm": exp_size,
                    "actual_size_mm": act_size,
                    "size_diff_mm": size_diffs,
                }
            )
        else:
            matched.append(eid)

    unexpected_in_model = [eid for eid in actual_by_id if eid not in manifest_ids]
    ready_total = validation.get("ready_count", 0)
    coverage = round(len(matched) / ready_total, 4) if ready_total > 0 else 0.0

    return {
        "project_id": manifest.get("project_id"),
        "passed": len(missing) == 0 and len(deviations) == 0 and len(duplicates) == 0,
        "coverage_ratio": coverage,
        "ready_expected_count": ready_total,
        "matched_count": len(matched),
        "missing_elements": missing,
        "deviation_elements": deviations,
        "duplicate_elements": duplicates,
        "non_geometric_or_pending": non_geometric_or_pending,
        "unexpected_model_elements": unexpected_in_model,
    }
