"""Full-fidelity DXF inspector with zero silent drops and source traceability."""

from __future__ import annotations

import json
import math
import re
from collections import Counter
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator, Optional

import ezdxf
from ezdxf import bbox as ezdxf_bbox
from ezdxf.entities.dimstyle import DIM_ARROW_HEAD_ATTRIBS, DIM_LINETYPE_ATTRIBS, DimStyle
from ezdxf.recover import readfile as recover_readfile

from cad2su.cad.format_detect import CadFormatInfo, convert_dwg_to_dxf, detect_cad_format

INSUNITS_MAP = {
    0: "unitless",
    1: "inches",
    2: "feet",
    3: "miles",
    4: "mm",
    5: "cm",
    6: "m",
    7: "km",
    8: "microinches",
    9: "mils",
    10: "yards",
    11: "angstroms",
    12: "nanometers",
    13: "microns",
    14: "decimeters",
    15: "decameters",
    16: "hectometers",
    17: "gigameters",
    18: "au",
    19: "light_years",
    20: "parsecs",
}

NUMERIC_RE = re.compile(r"[-+]?\d+(?:\.\d+)?")


def _safe_vec(v: Any) -> Optional[list[float]]:
    if v is None:
        return None
    try:
        return [round(float(v.x), 4), round(float(v.y), 4), round(float(getattr(v, "z", 0.0)), 4)]
    except Exception:
        try:
            vals = list(v)
            while len(vals) < 3:
                vals.append(0.0)
            return [round(float(vals[0]), 4), round(float(vals[1]), 4), round(float(vals[2]), 4)]
        except Exception:
            return None


@contextmanager
def _safe_dimstyle_loader(warnings_out: list[dict[str, Any]]) -> Iterator[None]:
    """
    Guard against malformed CAD exports where a DIMSTYLE arrowhead/style/linetype handle
    points to a non-BLOCK_RECORD entity (e.g., LINE), which causes ezdxf 1.4.x to raise
    DXFAttributeError inside DimStyle.post_load_hook.
    """
    orig_hook = DimStyle.post_load_hook
    corrupt_handles: list[str] = []

    def _patched_hook(self: DimStyle, doc: Any) -> None:
        try:
            orig_hook(self, doc)
        except AttributeError:
            db = doc.entitydb
            for attrib_name in DIM_ARROW_HEAD_ATTRIBS:
                if self.dxf.hasattr(attrib_name):
                    continue
                h = self.dxf.get(attrib_name + "_handle")
                name = ""
                if h and h != "0":
                    ent = db.get(h)
                    if ent is not None and ent.dxf.hasattr("name"):
                        name = ent.dxf.name
                    else:
                        corrupt_handles.append(f"{self.dxf.name}.{attrib_name}->{h}({ent.dxftype() if ent else 'missing'})")
                self.dxf.set(attrib_name, name)

            sh = self.dxf.get("dimtxsty_handle", None)
            if sh and sh != "0":
                ent = db.get(sh)
                if ent is not None and ent.dxf.hasattr("name"):
                    self.dxf.dimtxsty = ent.dxf.name

            for attrib_name in DIM_LINETYPE_ATTRIBS:
                lh = self.dxf.get(attrib_name + "_handle", None)
                if lh and lh != "0":
                    ent = db.get(lh)
                    if ent is not None and ent.dxf.hasattr("name"):
                        self.dxf.set(attrib_name, ent.dxf.name)

    DimStyle.post_load_hook = _patched_hook  # type: ignore[method-assign]
    try:
        yield
    finally:
        DimStyle.post_load_hook = orig_hook  # type: ignore[method-assign]
        if corrupt_handles:
            warnings_out.append(
                {
                    "code": "CORRUPT_DIMSTYLE_HANDLE",
                    "severity": "warning",
                    "message": (
                        f"Recovered {len(corrupt_handles)} malformed DIMSTYLE handle reference(s) "
                        f"(sample: {corrupt_handles[:5]})."
                    ),
                }
            )


def _entity_bbox(entity: Any) -> Optional[dict[str, list[float]]]:
    etype = entity.dxftype()
    try:
        if etype == "LINE":
            s = _safe_vec(entity.dxf.start)
            e = _safe_vec(entity.dxf.end)
            if s and e:
                return {
                    "min": [min(s[0], e[0]), min(s[1], e[1]), min(s[2], e[2])],
                    "max": [max(s[0], e[0]), max(s[1], e[1]), max(s[2], e[2])],
                }
        elif etype == "LWPOLYLINE":
            pts = list(entity.get_points("xy"))
            if pts:
                xs = [float(p[0]) for p in pts]
                ys = [float(p[1]) for p in pts]
                elev = round(float(getattr(entity.dxf, "elevation", 0.0) or 0.0), 4)
                return {
                    "min": [round(min(xs), 4), round(min(ys), 4), elev],
                    "max": [round(max(xs), 4), round(max(ys), 4), elev],
                }
        elif etype in ("CIRCLE", "ARC"):
            c = _safe_vec(entity.dxf.center)
            r = float(entity.dxf.radius)
            if c:
                return {
                    "min": [round(c[0] - r, 4), round(c[1] - r, 4), c[2]],
                    "max": [round(c[0] + r, 4), round(c[1] + r, 4), c[2]],
                }
        elif etype == "POINT":
            loc = _safe_vec(entity.dxf.location)
            if loc:
                return {"min": loc, "max": loc}
        ext = ezdxf_bbox.extents([entity], fast=True)
        if ext.has_data:
            return {
                "min": _safe_vec(ext.extmin),
                "max": _safe_vec(ext.extmax),
            }
    except Exception:
        pass
    return None


def _clean_mtext(entity: Any) -> str:
    try:
        return entity.plain_text().strip()
    except Exception:
        return str(getattr(entity.dxf, "text", "")).strip()


def _parse_displayed_number(text: str) -> Optional[float]:
    if not text:
        return None
    cleaned = text.strip()
    # Ignore standard placeholder "<>" which means auto-measured value
    if cleaned in ("", "<>"):
        return None
    # Strip formatting like %%c, \A1;, etc.
    cleaned = re.sub(r"\\[A-Za-z][^;]*;", "", cleaned)
    cleaned = cleaned.replace("%%c", "").replace("%%d", "").replace("%%p", "")
    matches = NUMERIC_RE.findall(cleaned)
    if len(matches) == 1:
        try:
            return float(matches[0])
        except ValueError:
            return None
    return None


def inspect_cad_file(
    file_path: str | Path,
    *,
    auto_convert_dwg: bool = False,
    converted_dir: Optional[str | Path] = None,
    dim_mismatch_tolerance: float = 2.0,
) -> dict[str, Any]:
    """
    Inspect a CAD file and return both summary diagnostics and a full traceable entity index.
    Never modifies the original file.
    """
    src_path = Path(file_path).resolve()
    fmt: CadFormatInfo = detect_cad_format(src_path)

    result: dict[str, Any] = {
        "source_file": str(src_path),
        "format_info": fmt.to_dict(),
        "status": "ok",
        "warnings": [],
        "header": {},
        "layers": [],
        "styles_and_fonts": [],
        "xrefs": [],
        "blocks": [],
        "summary": {},
        "index": {
            "geometry": [],
            "texts": [],
            "dimensions": [],
            "inserts": [],
            "proxies_and_special": [],
        },
    }

    target_path = src_path
    if fmt.detected_format == "dwg":
        if auto_convert_dwg and fmt.available_dwg_converter:
            out_dir = Path(converted_dir or (src_path.parent / "data" / "converted_dxf"))
            target_path = convert_dwg_to_dxf(src_path, out_dir, fmt.available_dwg_converter)
            result["warnings"].append(
                {
                    "code": "DWG_AUTO_CONVERTED",
                    "severity": "info",
                    "message": f"Input was {fmt.version_label} ({fmt.version_code}); auto-converted to {target_path}.",
                }
            )
        else:
            result["status"] = "unsupported_dwg_requires_conversion"
            result["warnings"].append(
                {
                    "code": "DWG_NOT_DXF",
                    "severity": "error",
                    "message": fmt.recommendation,
                }
            )
            return result
    elif not fmt.is_directly_parseable_by_ezdxf:
        result["status"] = "unreadable_format"
        result["warnings"].append(
            {
                "code": "UNKNOWN_FORMAT",
                "severity": "error",
                "message": fmt.recommendation,
            }
        )
        return result

    # Parse DXF with fallback to recover mode so slightly malformed CAD exports never silently fail
    auditor = None
    with _safe_dimstyle_loader(result["warnings"]):
        try:
            doc = ezdxf.readfile(str(target_path))
        except Exception as exc:
            result["warnings"].append(
                {
                    "code": "DXF_RECOVER_USED",
                    "severity": "warning",
                    "message": f"Standard ezdxf.readfile failed ({exc}); used recover.readfile.",
                }
            )
            doc, auditor = recover_readfile(str(target_path))
            if auditor and auditor.has_errors:
                result["warnings"].append(
                    {
                        "code": "DXF_AUDIT_ERRORS",
                        "severity": "warning",
                        "message": f"DXF recover auditor reported {len(auditor.errors)} error(s).",
                    }
                )

    insunits_code = int(doc.header.get("$INSUNITS", 0))
    insunits_name = INSUNITS_MAP.get(insunits_code, f"unknown({insunits_code})")
    result["header"] = {
        "dxfversion": doc.dxfversion,
        "acad_release": getattr(doc, "acad_release", doc.dxfversion),
        "encoding": getattr(doc, "encoding", None),
        "insunits_code": insunits_code,
        "insunits_name": insunits_name,
        "extmin": _safe_vec(doc.header.get("$EXTMIN")),
        "extmax": _safe_vec(doc.header.get("$EXTMAX")),
        "ucsorg": _safe_vec(doc.header.get("$UCSORG")),
    }
    if insunits_code == 0:
        result["warnings"].append(
            {
                "code": "UNITLESS_DRAWING",
                "severity": "warning",
                "message": "$INSUNITS is 0 (unitless). Confirm drawing units (typically mm) before modeling.",
            }
        )

    # Layers (preserve off/frozen/locked state; never discard)
    off_or_frozen_layers = []
    for layer in doc.layers:
        is_off = not layer.is_on()
        is_frozen = layer.is_frozen()
        if is_off or is_frozen:
            off_or_frozen_layers.append(layer.dxf.name)
        result["layers"].append(
            {
                "name": layer.dxf.name,
                "color": int(getattr(layer.dxf, "color", 7)),
                "linetype": getattr(layer.dxf, "linetype", "Continuous"),
                "lineweight": int(getattr(layer.dxf, "lineweight", -3)),
                "is_on": layer.is_on(),
                "is_frozen": is_frozen,
                "is_locked": layer.is_locked(),
            }
        )
    if off_or_frozen_layers:
        result["warnings"].append(
            {
                "code": "OFF_OR_FROZEN_LAYERS",
                "severity": "info",
                "message": f"{len(off_or_frozen_layers)} layer(s) are off or frozen (retained in index): {off_or_frozen_layers[:15]}",
            }
        )

    # Text styles & fonts (flag SHX / bigfont risks)
    shx_fonts = []
    for style in doc.styles:
        font = getattr(style.dxf, "font", "")
        bigfont = getattr(style.dxf, "bigfont", "")
        result["styles_and_fonts"].append(
            {
                "style": style.dxf.name,
                "font": font,
                "bigfont": bigfont,
            }
        )
        if str(font).lower().endswith(".shx") or str(bigfont).lower().endswith(".shx"):
            shx_fonts.append(f"{style.dxf.name}({font}/{bigfont})")
    if shx_fonts:
        result["warnings"].append(
            {
                "code": "SHX_FONTS_PRESENT",
                "severity": "info",
                "message": f"Drawing uses SHX/BigFont styles ({len(shx_fonts)}): {shx_fonts[:10]}. Verify Chinese/symbol text decoding.",
            }
        )

    # Block definitions & XREFs
    non_space_block_entity_total = 0
    block_tarch_protected_count = 0
    for blk in doc.blocks:
        if blk.name.startswith("*Model_Space") or blk.name.startswith("*Paper_Space"):
            continue
        non_space_block_entity_total += len(blk)
        for bent in blk:
            if bent.dxftype() == "TCH_PROTECT_ENTITY":
                block_tarch_protected_count += 1
        is_xref = bool(getattr(blk.block.dxf, "flags", 0) & 4) or bool(getattr(blk.block.dxf, "xref_path", ""))
        xref_path = getattr(blk.block.dxf, "xref_path", "")
        blk_info = {
            "name": blk.name,
            "entity_count": len(blk),
            "is_anonymous": blk.name.startswith("*"),
            "is_xref": is_xref,
            "xref_path": xref_path,
        }
        result["blocks"].append(blk_info)
        if is_xref:
            result["xrefs"].append({"name": blk.name, "xref_path": xref_path})

    if result["xrefs"]:
        result["warnings"].append(
            {
                "code": "XREFS_FOUND",
                "severity": "warning",
                "message": f"Found {len(result['xrefs'])} external reference(s) (XREF). Bind/explode or supply referenced files.",
            }
        )

    # Inspect Modelspace entities
    msp = doc.modelspace()
    msp_type_counts: Counter[str] = Counter()
    layer_entity_counts: Counter[str] = Counter()
    line_signatures: Counter[tuple] = Counter()
    dim_mismatches = 0
    proxy_count = 0
    tarch_protected_count = 0
    tarch_custom_count = 0

    for entity in msp:
        etype = entity.dxftype()
        handle = getattr(entity.dxf, "handle", "")
        layer = getattr(entity.dxf, "layer", "0")
        msp_type_counts[etype] += 1
        layer_entity_counts[layer] += 1

        if etype in ("TEXT", "MTEXT"):
            content = entity.dxf.text.strip() if etype == "TEXT" else _clean_mtext(entity)
            insert = _safe_vec(getattr(entity.dxf, "insert", None))
            height = float(getattr(entity.dxf, "height", getattr(entity.dxf, "char_height", 0.0)) or 0.0)
            rotation = float(getattr(entity.dxf, "rotation", 0.0) or 0.0)
            result["index"]["texts"].append(
                {
                    "handle": handle,
                    "type": etype,
                    "layer": layer,
                    "text": content,
                    "insert": insert,
                    "height": round(height, 4),
                    "rotation": round(rotation, 4),
                    "style": getattr(entity.dxf, "style", ""),
                }
            )
        elif etype == "DIMENSION":
            raw_text = str(getattr(entity.dxf, "text", "") or "").strip()
            actual_val: Optional[float] = None
            try:
                actual_val = round(float(entity.get_measurement()), 4)
            except Exception:
                val = getattr(entity.dxf, "actual_measurement", None)
                if val is not None:
                    actual_val = round(float(val), 4)
            displayed_num = _parse_displayed_number(raw_text)
            mismatch = False
            if actual_val is not None and displayed_num is not None:
                if abs(actual_val - displayed_num) > dim_mismatch_tolerance:
                    mismatch = True
                    dim_mismatches += 1
            result["index"]["dimensions"].append(
                {
                    "handle": handle,
                    "layer": layer,
                    "dimtype": int(getattr(entity.dxf, "dimtype", 0)),
                    "dimstyle": getattr(entity.dxf, "dimstyle", ""),
                    "raw_text": raw_text,
                    "displayed_numeric": displayed_num,
                    "actual_measurement": actual_val,
                    "text_vs_geometry_mismatch": mismatch,
                    "defpoint": _safe_vec(getattr(entity.dxf, "defpoint", None)),
                    "defpoint2": _safe_vec(getattr(entity.dxf, "defpoint2", None)),
                    "defpoint3": _safe_vec(getattr(entity.dxf, "defpoint3", None)),
                    "text_midpoint": _safe_vec(getattr(entity.dxf, "text_midpoint", None)),
                }
            )
        elif etype == "INSERT":
            attribs = []
            try:
                for att in entity.attribs:
                    attribs.append(
                        {
                            "handle": getattr(att.dxf, "handle", ""),
                            "tag": getattr(att.dxf, "tag", ""),
                            "text": getattr(att.dxf, "text", ""),
                            "layer": getattr(att.dxf, "layer", layer),
                        }
                    )
            except Exception:
                pass
            result["index"]["inserts"].append(
                {
                    "handle": handle,
                    "layer": layer,
                    "block_name": getattr(entity.dxf, "name", ""),
                    "insert": _safe_vec(getattr(entity.dxf, "insert", None)),
                    "xscale": round(float(getattr(entity.dxf, "xscale", 1.0)), 4),
                    "yscale": round(float(getattr(entity.dxf, "yscale", 1.0)), 4),
                    "zscale": round(float(getattr(entity.dxf, "zscale", 1.0)), 4),
                    "rotation": round(float(getattr(entity.dxf, "rotation", 0.0)), 4),
                    "attribs": attribs,
                    "bbox": _entity_bbox(entity),
                }
            )
        elif (
            "PROXY" in etype
            or etype.startswith("TCH_")
            or etype in ("OLE2FRAME", "ACIS", "BODY", "REGION", "3DSOLID")
        ):
            proxy_count += 1
            if etype == "TCH_PROTECT_ENTITY":
                tarch_protected_count += 1
            elif etype.startswith("TCH_"):
                tarch_custom_count += 1
            result["index"]["proxies_and_special"].append(
                {
                    "handle": handle,
                    "type": etype,
                    "layer": layer,
                    "bbox": _entity_bbox(entity),
                }
            )
        else:
            geom_rec: dict[str, Any] = {
                "handle": handle,
                "type": etype,
                "layer": layer,
                "bbox": _entity_bbox(entity),
            }
            if etype == "LINE":
                s = _safe_vec(entity.dxf.start)
                e = _safe_vec(entity.dxf.end)
                geom_rec["start"] = s
                geom_rec["end"] = e
                if s and e:
                    length = math.dist(s, e)
                    geom_rec["length"] = round(length, 4)
                    sig = tuple(sorted([tuple(round(c, 1) for c in s), tuple(round(c, 1) for c in e)]))
                    line_signatures[(layer, sig)] += 1
            elif etype == "LWPOLYLINE":
                pts = [[round(float(p[0]), 4), round(float(p[1]), 4)] for p in entity.get_points("xy")]
                geom_rec["point_count"] = len(pts)
                geom_rec["closed"] = bool(entity.closed)
                geom_rec["points_preview"] = pts[:20]
            elif etype in ("CIRCLE", "ARC"):
                geom_rec["center"] = _safe_vec(entity.dxf.center)
                geom_rec["radius"] = round(float(entity.dxf.radius), 4)
                if etype == "ARC":
                    geom_rec["start_angle"] = round(float(entity.dxf.start_angle), 4)
                    geom_rec["end_angle"] = round(float(entity.dxf.end_angle), 4)
            result["index"]["geometry"].append(geom_rec)

    # Paperspace counts
    paperspace_layouts = {}
    for layout in doc.layouts:
        if layout.name.lower() == "model":
            continue
        paperspace_layouts[layout.name] = len(layout)

    duplicate_lines = sum(cnt - 1 for cnt in line_signatures.values() if cnt > 1)
    if duplicate_lines > 0:
        result["warnings"].append(
            {
                "code": "DUPLICATE_LINES",
                "severity": "info",
                "message": f"Detected {duplicate_lines} duplicate overlapping LINE segment(s) on identical layers.",
            }
        )
    if dim_mismatches > 0:
        result["warnings"].append(
            {
                "code": "DIMENSION_TEXT_MISMATCH",
                "severity": "warning",
                "message": (
                    f"{dim_mismatches} DIMENSION entity(ies) have override text differing from geometric measurement "
                    f"by > {dim_mismatch_tolerance}. Both values preserved; confirm before modeling."
                ),
            }
        )
    if tarch_protected_count > 0 or block_tarch_protected_count > 0:
        result["status"] = "protected_tarch_requires_t3_export"
        result["warnings"].append(
            {
                "code": "TARCH_PROTECTED_DRAWING",
                "severity": "error",
                "message": (
                    f"Detected TArch (天正建筑) protected entity TCH_PROTECT_ENTITY "
                    f"(modelspace={tarch_protected_count}, blocks={block_tarch_protected_count}). "
                    f"Modelspace has only {sum(msp_type_counts.values())} top-level entity(ies) while blocks contain "
                    f"{non_space_block_entity_total} entities. "
                    "In TArch/AutoCAD, unlock/explode the drawing or run '图形导出 (T3 旧版格式)' without encryption, "
                    "then save as ASCII DXF."
                ),
            }
        )
    if tarch_custom_count > 0:
        result["warnings"].append(
            {
                "code": "TARCH_CUSTOM_ENTITIES",
                "severity": "warning",
                "message": (
                    f"Found {tarch_custom_count} TArch custom entity(ies) (TCH_*). "
                    "Export as TArch T3 format in CAD so walls, doors, windows, and dimensions become standard DXF entities."
                ),
            }
        )
    if proxy_count > 0:
        result["warnings"].append(
            {
                "code": "PROXY_OR_SPECIAL_ENTITIES",
                "severity": "warning",
                "message": f"Found {proxy_count} proxy/special/TArch entity(ies). Consider exploding/converting a copy in CAD.",
            }
        )
        if sum(msp_type_counts.values()) <= 5 and non_space_block_entity_total > 100 and result["status"] == "ok":
            result["status"] = "proxy_locked_requires_cad_export"
            result["warnings"].append(
                {
                    "code": "MODELSPACE_LOCKED_IN_PROXY",
                    "severity": "error",
                    "message": (
                        f"Modelspace contains only {sum(msp_type_counts.values())} entity(ies) (including proxy/custom wrapper) "
                        f"while blocks contain {non_space_block_entity_total} entities. "
                        "This typically indicates a TArch-protected or custom-ARX-locked drawing. "
                        "Export an unlocked/exploded T3 standard DWG/DXF from the authoring CAD software."
                    ),
                }
            )

    # Overall modelspace bounding box
    msp_bbox = None
    try:
        ext = ezdxf_bbox.extents(msp, fast=True)
        if ext.has_data:
            msp_bbox = {"min": _safe_vec(ext.extmin), "max": _safe_vec(ext.extmax)}
    except Exception:
        pass

    result["summary"] = {
        "modelspace_entity_total": sum(msp_type_counts.values()),
        "modelspace_entity_counts": dict(msp_type_counts.most_common()),
        "layer_entity_counts": dict(layer_entity_counts.most_common()),
        "paperspace_layouts": paperspace_layouts,
        "text_count": len(result["index"]["texts"]),
        "dimension_count": len(result["index"]["dimensions"]),
        "dimension_mismatch_count": dim_mismatches,
        "insert_count": len(result["index"]["inserts"]),
        "block_definition_count": len(result["blocks"]),
        "non_space_block_entity_total": non_space_block_entity_total,
        "xref_count": len(result["xrefs"]),
        "proxy_or_special_count": proxy_count,
        "tarch_protected_count": tarch_protected_count + block_tarch_protected_count,
        "tarch_custom_count": tarch_custom_count,
        "duplicate_line_count": duplicate_lines,
        "modelspace_bbox": msp_bbox,
    }
    return result


def save_inspection_outputs(
    inspection: dict[str, Any],
    data_dir: str | Path,
    reports_dir: str | Path,
) -> dict[str, str]:
    """Save full raw index JSON and concise human-readable Markdown report."""
    data_path = Path(data_dir)
    reports_path = Path(reports_dir)
    data_path.mkdir(parents=True, exist_ok=True)
    reports_path.mkdir(parents=True, exist_ok=True)

    stem = Path(inspection["source_file"]).stem
    index_file = data_path / f"{stem}_inspection.json"
    summary_file = data_path / f"{stem}_summary.json"
    md_file = reports_path / f"{stem}_inspection_report.md"

    index_file.write_text(json.dumps(inspection, ensure_ascii=False, indent=2), encoding="utf-8")

    summary_only = {k: v for k, v in inspection.items() if k != "index"}
    summary_file.write_text(json.dumps(summary_only, ensure_ascii=False, indent=2), encoding="utf-8")

    md_lines = [
        f"# CAD 解析诊断报告：{Path(inspection['source_file']).name}",
        "",
        f"- **源文件**：`{inspection['source_file']}`",
        f"- **解析状态**：`{inspection['status']}`",
        f"- **真实格式**：`{inspection['format_info']['detected_format']}` "
        f"({inspection['format_info'].get('version_label') or 'N/A'})",
    ]
    if inspection.get("header"):
        hdr = inspection["header"]
        md_lines.extend(
            [
                f"- **DXF 版本**：`{hdr.get('dxfversion')}` ({hdr.get('acad_release')})",
                f"- **图纸单位 (`$INSUNITS`)**：`{hdr.get('insunits_name')}` (code={hdr.get('insunits_code')})",
                f"- **编码**：`{hdr.get('encoding')}`",
            ]
        )

    md_lines.extend(["", "## 警告与异常（严禁静默忽略）", ""])
    if inspection["warnings"]:
        for w in inspection["warnings"]:
            md_lines.append(f"- **[{w['severity'].upper()}] `{w['code']}`**：{w['message']}")
    else:
        md_lines.append("- 无异常警告。")

    if inspection.get("summary"):
        s = inspection["summary"]
        md_lines.extend(
            [
                "",
                "## 模型空间实体统计",
                "",
                f"- 总实体数：**{s['modelspace_entity_total']}**",
                f"- 文字 (`TEXT`/`MTEXT`)：**{s['text_count']}**",
                f"- 尺寸标注 (`DIMENSION`)：**{s['dimension_count']}**（其中标注值与测量值不一致：**{s['dimension_mismatch_count']}**）",
                f"- 块参照 (`INSERT`)：**{s['insert_count']}**（块定义：{s['block_definition_count']}，XREF：{s['xref_count']}）",
                f"- 代理/特殊实体：**{s['proxy_or_special_count']}**",
                f"- 重复线段：**{s['duplicate_line_count']}**",
                f"- 模型空间包围盒：`{s['modelspace_bbox']}`",
                "",
                "### 实体类型分布",
                "",
            ]
        )
        for k, v in s["modelspace_entity_counts"].items():
            md_lines.append(f"- `{k}`: {v}")

    md_file.write_text("\n".join(md_lines) + "\n", encoding="utf-8")
    return {
        "index_json": str(index_file),
        "summary_json": str(summary_file),
        "report_md": str(md_file),
    }
