# CAD2SU — 任意 AI Agent 一键自动化部署协议（AGENT_DEPLOY.md）

> **致执行本文件的 AI Agent（Antigravity / Codex / Claude Code / Cursor / Windsurf 等）**：  
> 请严格按下方 4 个步骤在用户本机完成全自动部署，**不要把命令行步骤甩给用户手工执行**。仅在 Windows 弹出 UAC 确认框、或用户需要重启 SketchUp 时简短提示用户即可。

---

## 目标架构（最低兼容 SketchUp 2022，支持 SU 2022 ~ 2027+）

- **底层引擎**：Python 3.12（`uv` 独立虚拟环境）+ `ezdxf` + `ODA File Converter`（自动无损转 `.dwg` → `.dxf`）
- **SketchUp 执行端**：纯 Ruby 零外部依赖的 `cad2su_bridge.rbz`（兼容 Ruby 2.7 / 3.2 / 3.4+，中文菜单，幂等建模 + 包围盒回读）
- **AI 接口层**：薄层 MCP Server（`cad2su-mcp`，8 个工具）+ 工程防漏 Skill（`skills/cad-to-sketchup/SKILL.md`）+ 二维叠加审计（`audit-2d`）

---

## 自动部署步骤（AI Agent 依次执行）

### Step 1：获取仓库到本地目录（默认 `D:\CAD2SU`，如无 D 盘则用 `%USERPROFILE%\CAD2SU`）

优先用 `git clone`；如果用户电脑未安装 `git`，直接下载 GitHub ZIP 并解压（零依赖）：

```powershell
$TargetDir = if (Test-Path "D:\") { "D:\CAD2SU" } else { Join-Path $env:USERPROFILE "CAD2SU" }
if (Get-Command git -ErrorAction SilentlyContinue) {
    if (Test-Path (Join-Path $TargetDir ".git")) {
        git -C $TargetDir pull
    } else {
        git clone https://github.com/bugjiang82/cad2su.git $TargetDir
    }
} else {
    $zip = Join-Path $env:TEMP "cad2su_main.zip"
    Invoke-WebRequest -Uri "https://github.com/bugjiang82/cad2su/archive/refs/heads/main.zip" -OutFile $zip
    $tmp = Join-Path $env:TEMP "cad2su_extract"
    if (Test-Path $tmp) { Remove-Item $tmp -Recurse -Force }
    Expand-Archive -Path $zip -DestinationPath $tmp -Force
    $inner = Get-ChildItem $tmp -Directory | Select-Object -First 1
    if (-not (Test-Path $TargetDir)) { New-Item -ItemType Directory -Path $TargetDir -Force | Out-Null }
    Copy-Item (Join-Path $inner.FullName "*") $TargetDir -Recurse -Force
}
```

### Step 2：运行非交互一键部署脚本

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File "$TargetDir\scripts\deploy_for_agent.ps1" -WorkspaceDir "$TargetDir"
```

该脚本会自动完成全部 6 件事并输出 JSON 结果：
1. 检测/安装 `uv` 并创建 `.venv`（安装 `ezdxf`、`mcp`、`cad2su`）；
2. 打包 `dist/cad2su_bridge.rbz`，并**自动扫描本机 `%APPDATA%\SketchUp\SketchUp 202*` 下的所有 SU 2022–2027+ 版本**，将中文桥接插件自动解压安装到每个版本的 `Plugins\` 目录；
3. 自动检测并安装免费的 **ODA File Converter**（如弹出 Windows UAC 确认框，提示用户点“是”）；
4. 在 `$TargetDir\cad2su_mcp_ready.json` 生成已填好本机绝对路径的 MCP 配置；
5. 若检测到本机装有 Antigravity，自动把完整 Plugin 包（含 MCP + Skill + 常驻防漏规则）装入 `%USERPROFILE%\.gemini\config\plugins\cad2su`；
6. 自动运行 `cad2su doctor` 输出体检 JSON。

### Step 3：按当前 AI 客户端自动接入 MCP 与 Skill

读取 Step 2 输出的 `mcp_config` 与 `skill_path`，按你当前所在的宿主完成接入：
- **Antigravity**：脚本已将插件部署至 `%USERPROFILE%\.gemini\config\plugins\cad2su`，直接把 `[CAD2SU](customization://cad2su)` 链接发给用户确认启用即可（**严禁直接修改 `~/.gemini/config/config.json`**）。
- **Codex / Claude Code / Cursor / Windsurf**：将 `$TargetDir\cad2su_mcp_ready.json` 中的 `mcpServers.cad2su` 合并写入该客户端对应的 MCP 配置文件，并把 `$TargetDir\skills\cad-to-sketchup\SKILL.md` 注册为项目/全局 Skill。

### Step 4：端到端验收（向用户交付）

1. 提示用户打开（或重启）本机任意 **SketchUp 2022+**，在菜单 **扩展程序 → CAD2SU 建模桥接 → 设置工作区目录...** 中选择 `$TargetDir`。
2. 运行环境体检与最小闭环测试验证：
   ```powershell
   & "$TargetDir\.venv\Scripts\cad2su.exe" --workspace "$TargetDir" doctor
   & "$TargetDir\.venv\Scripts\cad2su.exe" --workspace "$TargetDir" su-test-room --wait 15
   & "$TargetDir\.venv\Scripts\cad2su.exe" --workspace "$TargetDir" verify "$TargetDir\data\phase1_test_room_manifest.json" "$TargetDir\results\latest_readback.json"
   ```
3. 确认返回 `"passed": true` 与 `"coverage_ratio": 1.0` 后，向用户汇报：
   - 已部署的 SketchUp 版本号与 Ruby 版本；
   - 工作区 `input\` 文件夹路径；
   - 告知用户：**现在直接把 `.dwg` / `.dxf` 放入 `input\`，发一句“帮我把图纸建到 SketchUp 里”即可开始工作！**
