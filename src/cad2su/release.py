"""Environment doctor (`cad2su doctor`) and turnkey external release packager (`cad2su build-release`)."""

from __future__ import annotations

import json
import os
import platform
import shutil
import sys
import zipfile
from pathlib import Path
from typing import Any, Optional

from cad2su import __version__
from cad2su.bridge.file_queue import SketchUpFileBridge
from cad2su.cad.format_detect import find_dwg_converter


def find_installed_sketchup_plugin_dirs() -> list[dict[str, Any]]:
    """Scan %APPDATA%\\SketchUp\\SketchUp 202* for SU 2022+ plugin directories."""
    appdata = os.environ.get("APPDATA")
    if not appdata:
        return []
    su_root = Path(appdata) / "SketchUp"
    if not su_root.is_dir():
        return []

    found: list[dict[str, Any]] = []
    try:
        children = sorted(su_root.iterdir())
    except OSError:
        return []
    for child in children:
        if not child.is_dir() or not child.name.lower().startswith("sketchup "):
            continue
        year_str = child.name.split()[-1]
        try:
            year = int(year_str)
        except ValueError:
            continue
        plugins_dir = child / "SketchUp" / "Plugins"
        bridge_rb = plugins_dir / "cad2su_bridge.rb"
        found.append(
            {
                "version_name": child.name,
                "year": year,
                "supported_2022_plus": year >= 2022,
                "plugins_dir": str(plugins_dir),
                "plugins_dir_exists": plugins_dir.is_dir(),
                "bridge_installed": bridge_rb.is_file(),
            }
        )
    return found


def run_doctor(workspace_root: str | Path) -> dict[str, Any]:
    """Run full environment health check for Python, ODA, SketchUp 2022+, and Bridge heartbeat."""
    ws = Path(workspace_root).resolve()
    checks: list[dict[str, Any]] = []

    # 1. Python + core libs
    ezdxf_ver = None
    mcp_ver = None
    try:
        import ezdxf

        ezdxf_ver = getattr(ezdxf, "__version__", "installed")
    except Exception:
        pass
    try:
        import importlib.metadata

        mcp_ver = importlib.metadata.version("mcp")
    except Exception:
        pass

    checks.append(
        {
            "name": "Python 与核心依赖",
            "ok": bool(ezdxf_ver and mcp_ver),
            "detail": f"Python {platform.python_version()} | ezdxf={ezdxf_ver or '未安装'} | mcp={mcp_ver or '未安装'}",
            "fix": "" if (ezdxf_ver and mcp_ver) else "运行 uv sync --python 3.12 安装依赖",
        }
    )

    # 2. DWG converter
    conv = find_dwg_converter()
    checks.append(
        {
            "name": "DWG 自动转档器 (ODA / LibreDWG)",
            "ok": bool(conv),
            "detail": conv or "未检测到（仍可直接解析 ASCII DXF，但 .dwg 需安装 ODA 自动转档）",
            "fix": "" if conv else "运行 winget install -e --id ODA.ODAFileConverter 安装免费 ODA",
        }
    )

    # 3. Live SketchUp Bridge heartbeat & 4. Installed SketchUp 2022+ plugin dirs
    bridge = SketchUpFileBridge(ws)
    su_env = bridge.read_su_env()
    live_ok = bool(su_env.get("connected") and su_env.get("supported", True))

    su_dirs = find_installed_sketchup_plugin_dirs()
    supported_su = [s for s in su_dirs if s["supported_2022_plus"]]
    installed_su = [s for s in supported_su if s["bridge_installed"]]
    plugin_ok = len(installed_su) > 0 or live_ok
    if len(installed_su) > 0:
        su_detail = (
            f"检测到 {len(supported_su)} 个 SU 2022+ 版本，其中 {len(installed_su)} 个已装桥接插件："
            + ", ".join(f"{s['version_name']}({'已装' if s['bridge_installed'] else '未装'})" for s in supported_su)
        )
    elif live_ok:
        su_detail = f"已通过实时心跳确认 SketchUp {su_env.get('su_version')} 插件在线（Bridge v{su_env.get('bridge_version')}）"
    else:
        su_detail = "未检测到已装插件的 SU 2022+ 目录"

    checks.append(
        {
            "name": "本机 SketchUp 2022+ 插件安装状态",
            "ok": plugin_ok,
            "detail": su_detail,
            "fix": "" if plugin_ok else "运行 安装向导.bat 或在 SketchUp 扩展程序管理器安装 cad2su_bridge.rbz",
            "sketchup_versions": su_dirs,
        }
    )

    checks.append(
        {
            "name": "SketchUp 实时桥接通信",
            "ok": live_ok,
            "detail": (
                f"已连接 SketchUp {su_env.get('su_version')} (Ruby {su_env.get('ruby_version')}, "
                f"Bridge v{su_env.get('bridge_version')}, 监听={'运行中' if su_env.get('watcher_running') else '已停止'})"
                if live_ok
                else su_env.get("message", "未检测到 su_env.json")
            ),
            "fix": "" if live_ok else "打开 SketchUp，在 扩展程序 → CAD2SU 建模桥接 → 设置工作区目录 指向当前工作区",
        }
    )

    all_ok = all(c["ok"] for c in checks)
    return {
        "cad2su_version": __version__,
        "workspace": str(ws),
        "ready_to_use": all_ok,
        "checks": checks,
    }


def package_rbz(su_extension_dir: str | Path, out_rbz_path: str | Path) -> Path:
    """Package su_extension/ into a clean SketchUp .rbz archive."""
    ext_dir = Path(su_extension_dir).resolve()
    out_path = Path(out_rbz_path).resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for item in sorted(ext_dir.rglob("*")):
            if item.is_file() and item.suffix in (".rb", ".json", ".txt", ".md"):
                if item.name == "build_rbz.py":
                    continue
                zf.write(item, item.relative_to(ext_dir))
    return out_path


def build_release_bundle(
    workspace_root: str | Path,
    *,
    release_version: str = "0.2.0",
    out_root: Optional[str | Path] = None,
) -> dict[str, Any]:
    """
    Build a clean, self-contained external release folder and Windows ZIP under dist/:
      dist/CAD2SU_v<ver>/
        ├── 安装向导.bat
        ├── 环境体检.bat
        ├── 使用说明.md
        ├── cad2su_bridge.rbz
        ├── scripts/install_wizard.ps1
        ├── plugin/           (Antigravity standard plugin bundle: plugin.json, mcp_config.json, skills/, rules/, assets/)
        ├── mcp_configs/      (Codex / Claude / Cursor / Antigravity ready-to-use templates)
        └── app/              (Clean Python source, pyproject.toml, config/, su_extension/, skills/)
    """
    ws = Path(workspace_root).resolve()
    dist_dir = Path(out_root).resolve() if out_root else (ws / "dist")
    bundle_name = f"CAD2SU_v{release_version}"
    bundle_dir = dist_dir / bundle_name
    if bundle_dir.exists():
        shutil.rmtree(bundle_dir)
    bundle_dir.mkdir(parents=True, exist_ok=True)

    # 1. Build fresh .rbz directly into release root
    rbz_path = package_rbz(ws / "su_extension", bundle_dir / "cad2su_bridge.rbz")

    # 2. Copy clean Python app (excluding .venv, input drawings, logs, caches, dist, data)
    app_dir = bundle_dir / "app"
    app_dir.mkdir(parents=True, exist_ok=True)
    for fname in ("pyproject.toml", "README.md"):
        src_f = ws / fname
        if src_f.is_file():
            shutil.copy2(src_f, app_dir / fname)

    ignore = shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo", ".pytest_cache", ".venv", "*.tmp")
    for sub_name in ("src", "config", "su_extension", "skills"):
        src_sub = ws / sub_name
        if src_sub.is_dir():
            shutil.copytree(src_sub, app_dir / sub_name, ignore=ignore)

    # Create empty standard workspace subfolders in bundle root for immediate out-of-box use
    for empty_dir in ("input", "data", "jobs", "results", "reports", "logs"):
        (bundle_dir / empty_dir).mkdir(parents=True, exist_ok=True)
        (bundle_dir / empty_dir / ".gitkeep").write_text("", encoding="utf-8")

    # 3. Copy Antigravity-standard Plugin bundle + installer scripts + user guide
    rel_src = ws / "release_assets"
    if (rel_src / "plugin").is_dir():
        shutil.copytree(rel_src / "plugin", bundle_dir / "plugin", ignore=ignore)
        # Keep plugin skill synchronized with canonical skills/cad-to-sketchup/SKILL.md
        canon_skill = ws / "skills" / "cad-to-sketchup" / "SKILL.md"
        if canon_skill.is_file():
            dest_skill = bundle_dir / "plugin" / "skills" / "cad-to-sketchup" / "SKILL.md"
            dest_skill.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(canon_skill, dest_skill)

    if (rel_src / "scripts").is_dir():
        shutil.copytree(rel_src / "scripts", bundle_dir / "scripts", ignore=ignore)

    for top_file in ("安装向导.bat", "环境体检.bat", "使用说明.md"):
        src_top = rel_src / top_file
        if src_top.is_file():
            shutil.copy2(src_top, bundle_dir / top_file)

    # 4. Generate generic MCP config templates (will be personalized by install_wizard.ps1 on target PC)
    mcp_dir = bundle_dir / "mcp_configs"
    mcp_dir.mkdir(parents=True, exist_ok=True)
    sample_cfg = {
        "mcpServers": {
            "cad2su": {
                "command": "uv",
                "args": ["--directory", "<INSTALL_DIR>/app", "run", "cad2su-mcp"],
                "env": {"CAD2SU_WORKSPACE": "<INSTALL_DIR>"},
            }
        }
    }
    (mcp_dir / "mcp_config_template.json").write_text(
        json.dumps(sample_cfg, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    # 5. Zip entire release bundle cleanly
    zip_path = dist_dir / f"{bundle_name}_Windows.zip"
    if zip_path.exists():
        zip_path.unlink()
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for item in sorted(bundle_dir.rglob("*")):
            if item.is_file():
                zf.write(item, item.relative_to(dist_dir))

    return {
        "status": "ok",
        "release_version": release_version,
        "bundle_dir": str(bundle_dir),
        "zip_path": str(zip_path),
        "zip_size_kb": round(zip_path.stat().st_size / 1024.0, 1),
        "rbz_path": str(rbz_path),
    }
