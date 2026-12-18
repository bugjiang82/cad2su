"""Magic-byte format detection for DXF/DWG files and optional DWG->DXF conversion."""

from __future__ import annotations

import os
import shutil
import subprocess
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Optional

DWG_VERSION_MAP = {
    b"AC1006": "AutoCAD R10 DWG",
    b"AC1009": "AutoCAD R11/R12 DWG",
    b"AC1012": "AutoCAD R13 DWG",
    b"AC1014": "AutoCAD R14 DWG",
    b"AC1015": "AutoCAD 2000-2002 DWG",
    b"AC1018": "AutoCAD 2004-2006 DWG",
    b"AC1021": "AutoCAD 2007-2009 DWG",
    b"AC1024": "AutoCAD 2010-2012 DWG",
    b"AC1027": "AutoCAD 2013-2017 DWG",
    b"AC1032": "AutoCAD 2018-2025+ DWG",
}

BINARY_DXF_SENTINEL = b"AutoCAD Binary DXF\r\n\x1a\x00"


@dataclass
class CadFormatInfo:
    file_path: str
    file_size_bytes: int
    extension: str
    detected_format: str  # "ascii_dxf" | "binary_dxf" | "dwg" | "unknown"
    version_code: Optional[str]
    version_label: Optional[str]
    extension_mismatch: bool
    is_directly_parseable_by_ezdxf: bool
    available_dwg_converter: Optional[str]
    recommendation: str

    def to_dict(self) -> dict:
        return asdict(self)


def find_dwg_converter(extra_paths: Optional[list[str]] = None) -> Optional[str]:
    """Locate ODAFileConverter or dwg2dxf (LibreDWG) on the system."""
    for cmd in ("ODAFileConverter", "dwg2dxf"):
        found = shutil.which(cmd)
        if found:
            return found

    candidates = list(extra_paths or []) + [
        r"C:\Program Files\ODA\ODAFileConverter\ODAFileConverter.exe",
        r"C:\Program Files (x86)\ODA\ODAFileConverter\ODAFileConverter.exe",
    ]
    # Also scan versioned ODA directories (e.g. ODAFileConverter 25.4.0)
    for root in (Path(r"C:\Program Files\ODA"), Path(r"C:\Program Files (x86)\ODA")):
        if root.exists():
            for exe in root.rglob("ODAFileConverter.exe"):
                candidates.append(str(exe))

    for path in candidates:
        if path and Path(path).is_file():
            return str(Path(path))
    return None


def detect_cad_format(
    file_path: str | Path,
    extra_converter_paths: Optional[list[str]] = None,
) -> CadFormatInfo:
    """Inspect magic bytes of a CAD file without modifying it."""
    path = Path(file_path)
    if not path.is_file():
        raise FileNotFoundError(f"CAD file not found: {path}")

    size = path.stat().st_size
    ext = path.suffix.lower()
    with path.open("rb") as f:
        head = f.read(4096)

    converter = find_dwg_converter(extra_converter_paths)

    # 1. Binary DXF
    if head.startswith(BINARY_DXF_SENTINEL):
        return CadFormatInfo(
            file_path=str(path.resolve()),
            file_size_bytes=size,
            extension=ext,
            detected_format="binary_dxf",
            version_code=None,
            version_label="AutoCAD Binary DXF",
            extension_mismatch=(ext != ".dxf"),
            is_directly_parseable_by_ezdxf=True,
            available_dwg_converter=converter,
            recommendation="Binary DXF is directly readable by ezdxf.",
        )

    # 2. DWG (magic header AC10xx followed by binary bytes)
    magic6 = head[:6]
    if magic6 in DWG_VERSION_MAP:
        code = magic6.decode("ascii")
        label = DWG_VERSION_MAP[magic6]
        mismatch = ext == ".dxf"
        if converter:
            rec = (
                f"Detected {label} ({code})"
                + (" with misnamed .dxf extension. " if mismatch else ". ")
                + f"Can auto-convert non-destructively to ASCII DXF via {converter}."
            )
        else:
            rec = (
                f"Detected {label} ({code})"
                + (" (file has .dxf extension, but binary header is DWG!). " if mismatch else ". ")
                + "ezdxf cannot parse raw DWG directly. Please either: "
                "(1) save/export as ASCII DXF (AutoCAD 2013/2018 DXF) from CAD software, or "
                "(2) install free ODA File Converter so cad2su can auto-convert DWG to DXF."
            )
        return CadFormatInfo(
            file_path=str(path.resolve()),
            file_size_bytes=size,
            extension=ext,
            detected_format="dwg",
            version_code=code,
            version_label=label,
            extension_mismatch=mismatch,
            is_directly_parseable_by_ezdxf=False,
            available_dwg_converter=converter,
            recommendation=rec,
        )

    # 3. ASCII DXF heuristic: look for group code 0 / SECTION near start
    stripped = head.lstrip(b"\xef\xbb\xbf \t\r\n")
    lines = [ln.strip() for ln in stripped.splitlines()[:20]]
    is_ascii_dxf = (
        len(lines) >= 2
        and (
            (lines[0] == b"0" and lines[1].upper() == b"SECTION")
            or (lines[0] == b"999" and b"SECTION" in [x.upper() for x in lines[:10]])
        )
    )
    if is_ascii_dxf:
        return CadFormatInfo(
            file_path=str(path.resolve()),
            file_size_bytes=size,
            extension=ext,
            detected_format="ascii_dxf",
            version_code=None,
            version_label="ASCII DXF",
            extension_mismatch=(ext != ".dxf"),
            is_directly_parseable_by_ezdxf=True,
            available_dwg_converter=converter,
            recommendation="ASCII DXF is directly readable by ezdxf.",
        )

    return CadFormatInfo(
        file_path=str(path.resolve()),
        file_size_bytes=size,
        extension=ext,
        detected_format="unknown",
        version_code=None,
        version_label="Unknown CAD/Binary Format",
        extension_mismatch=True,
        is_directly_parseable_by_ezdxf=False,
        available_dwg_converter=converter,
        recommendation="Unrecognized header. Verify the file is a valid DXF or DWG.",
    )


def convert_dwg_to_dxf(
    dwg_path: str | Path,
    output_dir: str | Path,
    converter_path: Optional[str] = None,
    target_version: str = "ACAD2018",
) -> Path:
    """Non-destructively convert a DWG file (even if named .dxf) to ASCII DXF."""
    src = Path(dwg_path).resolve()
    out_dir = Path(output_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    converter = converter_path or find_dwg_converter()
    if not converter:
        raise RuntimeError(
            "No DWG converter found (ODAFileConverter or dwg2dxf). "
            "Install ODA File Converter or export ASCII DXF from CAD."
        )

    conv_name = Path(converter).name.lower()
    if "odafileconverter" in conv_name:
        # ODA requires input folder & .dwg extension; stage a temporary copy without modifying src
        staging = out_dir / "_oda_in"
        staging.mkdir(parents=True, exist_ok=True)
        staged_dwg = staging / f"{src.stem}.dwg"
        shutil.copy2(src, staged_dwg)
        cmd = [
            converter,
            str(staging),
            str(out_dir),
            target_version,
            "DXF",
            "0",  # recurse = false
            "1",  # audit = true
            staged_dwg.name,
        ]
        subprocess.run(cmd, check=True)
        expected = out_dir / f"{src.stem}.dxf"
        if not expected.is_file():
            raise RuntimeError(f"ODAFileConverter did not produce expected file: {expected}")
        return expected

    if "dwg2dxf" in conv_name:
        expected = out_dir / f"{src.stem}.dxf"
        subprocess.run([converter, "-o", str(expected), str(src)], check=True)
        if not expected.is_file():
            raise RuntimeError(f"dwg2dxf did not produce expected file: {expected}")
        return expected

    raise RuntimeError(f"Unsupported DWG converter binary: {converter}")
