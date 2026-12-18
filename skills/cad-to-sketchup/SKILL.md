---
name: cad-to-sketchup
description: End-to-end engineering workflow for converting architectural CAD drawings (DXF/DWG: plan, elevation, section) into verifiable, traceable SketchUp 2022+ 3D models with zero silent omissions. Use whenever the user provides CAD/DXF drawings to model in SketchUp or asks to verify a SketchUp model against CAD drawings.
---

# CAD-to-SketchUp Verifiable Modeling Workflow (SU 2022+)

This skill enforces strict architectural modeling discipline so CAD annotations, dimensions, and construction details are **never silently dropped or hallucinated**.

## Non-Negotiable Rules

1. **Never model directly from raw CAD files.** Always inspect format, extract full index, analyze views, and build a verified Building Information Manifest first.
2. **Never modify original input drawings.** Keep all raw CAD files untouched; write converted DXF, indices, manifests, jobs, and reports to `data/`, `jobs/`, `results/`, `reports/`.
3. **Never silently resolve conflicts or guess missing dimensions.**
   - If a file has a `.dxf` extension but binary DWG header (`AC10xx`), stop and report it immediately (or convert non-destructively via ODAFileConverter / `dwg2dxf` if installed).
   - If `DIMENSION` display text differs from geometric measurement (`text_vs_geometry_mismatch == true`), preserve both values and require user confirmation.
   - If view classification (plan / elevation / section) has confidence `< 0.7`, stop and ask the user to confirm view boundaries.
   - Any CAD detail that cannot yet be modeled as 3D geometry MUST still enter the manifest with `status: "non_geometric"` or `"deferred"` so nothing disappears without a trace.
4. **Enforce cross-version SketchUp 2022+ safety.**
   - All manifest coordinates and dimensions MUST be in **millimeters (`mm`)**.
   - Never rely on ad-hoc Ruby snippets for final production modeling; always submit validated manifest JSON to `CAD2SU Bridge` so every element gets a stable `element_id`, `Tag`, and `source_refs` attribute for idempotent updates and readback.
5. **Mandatory readback verification.** Modeling is NOT finished until `su_verify_model` (or `cad2su verify`) runs against SketchUp's actual readback JSON and reports coverage, missing items, and dimensional deviations.

---

## Standard 9-Step Procedure

Use either the **`cad2su` MCP tools** (preferred when mounted) or the **`cad2su` CLI** (`uv run cad2su ...`).

### Step 1: Environment & Input Inventory
- Check connected SketchUp version and capabilities via `su_get_env` (or `cad2su su-env`).
- Run `dxf_inspect` (or `cad2su inspect <file>`) on every input CAD file.
- Report format, version, `$INSUNITS`, layer count (including off/frozen layers), text/dimension/block counts, XREFs, proxies, and all warnings.
- **Gate**: If `status != "ok"` (e.g. DWG misnamed as `.dxf` with no converter installed), stop and give the user exact conversion steps.

### Step 2: View Identification
- Run `dxf_extract_views` (or `cad2su views <file>`) to determine `single_view` vs `single_file_multi_view`.
- Present detected view bounding boxes and types (`plan` / `elevation` / `section`) to the user.
- **Gate**: If `needs_user_confirmation == true`, ask the user to confirm view mapping before cross-view linking.

### Step 3: Cross-View Semantic Linking, Manifest Construction & Pre-Model 2D Audit
- Link plan footprints (XY position, wall thickness, door/window locations) with elevation/section heights and levels (Z elevation, wall height, sill/lintel heights, roof slope).
- **Entity-driven extraction only**:
  - NEVER generate grid columns by assuming every grid intersection has a column — read actual column blocks AND check layer `0` for embedded core shear-wall columns.
  - NEVER filter out short wall piers (`>= 100 mm`) flanking doors/columns.
- Write `data/<project>_manifest.json` adhering to the `cad2su` manifest schema:
  - Every element has a unique `element_id`, `category`, `level`, `position` (`x_mm`, `y_mm`, `z_mm`), `parameters`, `source_refs` (`file`, `view_id`, `layer`, `entity_handles`), `confidence`, `status`, and `issues`.
- Run `bim_validate_manifest` (or `cad2su manifest-check <manifest>`) to generate `reports/<project>_checklist.md`.
- **Mandatory Pre-Model 2D Overlay Audit**: Run `bim_audit_2d` (or `cad2su audit-2d <dxf> <manifest>`) on key floor slices and core zones to verify:
  - No uncovered CAD wall/column omissions (`uncovered_hotspots`);
  - Zero phantom/misplaced manifest elements (`phantom_element_count == 0`).
- **Gate**: Present the checklist, 2D audit summary/SVG, and all conflicts / `needs_confirmation` items to the user. Do NOT start 3D modeling until the audit passes and the user approves the manifest.

### Step 4: Staged Idempotent Modeling in SketchUp 2022+
Execute modeling in strict architectural order using `su_apply_stage` (or `cad2su su-apply <manifest> --stage <stage>`):
1. `axis` / `level`
2. `slab` / `column` / `beam` / `wall`
3. `opening` / `door` / `window`
4. `roof` / `stair` / `railing`
5. `detail`

Because `CAD2SU Bridge` updates existing groups by `element_id`, individual failed elements can be rebuilt locally without wiping the whole model.

### Step 5: Mandatory Readback & Verification Report
- Run `su_verify_model` with `request_fresh_readback=true` (or `cad2su su-readback` followed by `cad2su verify <manifest> results/latest_readback.json`).
- Report:
  - Coverage ratio (`matched_count / ready_expected_count`)
  - Missing elements (with CAD `source_refs`)
  - Position/size deviations exceeding tolerance (`2 mm`)
  - Deferred / non-geometric / unresolved items
- If deviations or missing elements exist, fix only the affected `element_id` entries and re-verify.
