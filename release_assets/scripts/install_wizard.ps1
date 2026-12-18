# CAD2SU v0.2.0 一键安装向导 (Windows PowerShell 5.1 / 7+ 兼容)
$ErrorActionPreference = "Stop"

$InstallRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$AppDir = Join-Path $InstallRoot "app"
$RbzFile = Join-Path $InstallRoot "cad2su_bridge.rbz"
$McpOutDir = Join-Path $InstallRoot "mcp_configs"
$PluginSrc = Join-Path $InstallRoot "plugin"

Write-Host "==========================================================" -ForegroundColor Cyan
Write-Host "     CAD2SU v0.2.0 一键安装向导 (支持 SketchUp 2022+)" -ForegroundColor Cyan
Write-Host "==========================================================" -ForegroundColor Cyan
Write-Host "当前安装目录：$InstallRoot"
Write-Host ""

# ----------------------------------------------------------
# 1. 检查并安装 uv (Python 环境管理器)
# ----------------------------------------------------------
Write-Host "[1/5] 检查 Python 环境管理工具 uv ..." -ForegroundColor Yellow
$uvCmd = Get-Command uv -ErrorAction SilentlyContinue
if (-not $uvCmd) {
    $localUv = Join-Path $env:USERPROFILE ".local\bin\uv.exe"
    if (Test-Path $localUv) {
        $uvExe = $localUv
    } else {
        Write-Host "  未检测到 uv，正在通过官方脚本自动安装..." -ForegroundColor Gray
        try {
            winget install -e --id astral-sh.uv --accept-source-agreements --accept-package-agreements
        } catch {
            powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
        }
        $uvExe = if (Test-Path $localUv) { $localUv } else { (Get-Command uv -ErrorAction Stop).Source }
    }
} else {
    $uvExe = $uvCmd.Source
}
Write-Host "  [OK] uv 已就绪：$uvExe" -ForegroundColor Green

# ----------------------------------------------------------
# 2. 创建独立 Python 虚拟环境并安装依赖
# ----------------------------------------------------------
Write-Host ""
Write-Host "[2/5] 安装 CAD2SU 核心引擎依赖 (ezdxf / mcp)..." -ForegroundColor Yellow
Push-Location $AppDir
try {
    & $uvExe sync --python 3.12
    Write-Host "  [OK] Python 运行环境配置完成！" -ForegroundColor Green
} finally {
    Pop-Location
}

# ----------------------------------------------------------
# 3. 自动扫描并部署插件到本机所有 SketchUp 2022+ 版本
# ----------------------------------------------------------
Write-Host ""
Write-Host "[3/5] 扫描本机已安装的 SketchUp 2022 ~ 2027+ ..." -ForegroundColor Yellow
Add-Type -AssemblyName System.IO.Compression.FileSystem
$suBase = Join-Path $env:APPDATA "SketchUp"
$installedCount = 0

if (Test-Path $suBase) {
    $suDirs = Get-ChildItem $suBase -Directory | Where-Object { $_.Name -match "^SketchUp\s+(\d{4})$" }
    foreach ($d in $suDirs) {
        $year = [int]$Matches[1]
        if ($year -lt 2022) {
            Write-Host "  [跳过] $($d.Name)（低于最低兼容版本 SU 2022）" -ForegroundColor DarkGray
            continue
        }
        $pluginsDir = Join-Path $d.FullName "SketchUp\Plugins"
        if (-not (Test-Path $pluginsDir)) {
            New-Item -ItemType Directory -Path $pluginsDir -Force | Out-Null
        }
        Write-Host "  正在自动部署插件到 $($d.Name) -> $pluginsDir ..." -ForegroundColor Gray
        # 解压 .rbz 到 Plugins 目录（覆盖旧版）
        $zip = [System.IO.Compression.ZipFile]::OpenRead($RbzFile)
        try {
            foreach ($entry in $zip.Entries) {
                $destPath = Join-Path $pluginsDir $entry.FullName
                if ($entry.FullName.EndsWith("/") -or $entry.FullName.EndsWith("\")) {
                    New-Item -ItemType Directory -Path $destPath -Force | Out-Null
                } else {
                    $destParent = Split-Path $destPath -Parent
                    if (-not (Test-Path $destParent)) {
                        New-Item -ItemType Directory -Path $destParent -Force | Out-Null
                    }
                    [System.IO.Compression.ZipFileExtensions]::ExtractToFile($entry, $destPath, $true)
                }
            }
        } finally {
            $zip.Dispose()
        }
        Write-Host "  [OK] 已自动安装 CAD2SU 建模桥接插件到 $($d.Name)！" -ForegroundColor Green
        $installedCount++
    }
}

if ($installedCount -eq 0) {
    Write-Host "  [提示] 未在默认目录检测到已运行过的 SU 2022+。请打开 SketchUp -> 扩展程序管理器 -> 手动安装 cad2su_bridge.rbz。" -ForegroundColor DarkYellow
}

# ----------------------------------------------------------
# 4. 检查免费 ODA File Converter (用于自动转 .dwg -> .dxf)
# ----------------------------------------------------------
Write-Host ""
Write-Host "[4/5] 检查 DWG 自动转档器 (ODA File Converter)..." -ForegroundColor Yellow
$odaFound = Get-ChildItem "C:\Program Files\ODA", "C:\Program Files (x86)\ODA" -Recurse -Filter "ODAFileConverter.exe" -ErrorAction SilentlyContinue | Select-Object -First 1
if ($odaFound) {
    Write-Host "  [OK] 已检测到 ODA：$($odaFound.FullName)" -ForegroundColor Green
} else {
    $ans = Read-Host "  未检测到 ODA File Converter（安装后可直接拖入 .dwg 自动转档）。是否现在免费安装？[Y/n]"
    if ($ans -eq "" -or $ans -match "^[Yy]") {
        winget install -e --id ODA.ODAFileConverter --accept-source-agreements --accept-package-agreements
        Write-Host "  [OK] ODA File Converter 安装完成！" -ForegroundColor Green
    } else {
        Write-Host "  [跳过] 稍后仍可直接解析 ASCII DXF，或随时通过 winget install -e --id ODA.ODAFileConverter 补装。" -ForegroundColor DarkYellow
    }
}

# ----------------------------------------------------------
# 5. 自动生成各 AI 客户端的即用型 MCP 配置 & 可选装入 Antigravity Plugin
# ----------------------------------------------------------
Write-Host ""
Write-Host "[5/5] 生成已填好本机路径的 AI 客户端配置..." -ForegroundColor Yellow
$InstallForward = $InstallRoot -replace "\\", "/"
$AppForward = $AppDir -replace "\\", "/"

$mcpObj = @{
    mcpServers = @{
        cad2su = @{
            command = $uvExe
            args    = @("--directory", $AppForward, "run", "cad2su-mcp")
            env     = @{
                CAD2SU_WORKSPACE = $InstallForward
            }
        }
    }
}
$mcpJson = $mcpObj | ConvertTo-Json -Depth 6
if (-not (Test-Path $McpOutDir)) { New-Item -ItemType Directory -Path $McpOutDir -Force | Out-Null }
$readyCfg = Join-Path $McpOutDir "cad2su_mcp_ready.json"
[System.IO.File]::WriteAllText($readyCfg, $mcpJson, [System.Text.Encoding]::UTF8)
Write-Host "  [OK] 已生成即用型 MCP 配置：$readyCfg" -ForegroundColor Green

# 同步写入 plugin/mcp_config.json，并询问是否一键装入 Antigravity 插件目录
$pluginMcp = Join-Path $PluginSrc "mcp_config.json"
if (Test-Path $PluginSrc) {
    [System.IO.File]::WriteAllText($pluginMcp, $mcpJson, [System.Text.Encoding]::UTF8)
    $agyPlugins = Join-Path $env:USERPROFILE ".gemini\config\plugins"
    if (Test-Path (Split-Path $agyPlugins -Parent)) {
        $ansP = Read-Host "  检测到本机装有 Antigravity。是否一键安装 CAD2SU 插件包（含 MCP + Skill + 规则）？[Y/n]"
        if ($ansP -eq "" -or $ansP -match "^[Yy]") {
            $targetPlugin = Join-Path $agyPlugins "cad2su"
            if (Test-Path $targetPlugin) { Remove-Item $targetPlugin -Recurse -Force }
            Copy-Item $PluginSrc $targetPlugin -Recurse -Force
            Write-Host "  [OK] 已安装 Antigravity 插件到：$targetPlugin" -ForegroundColor Green
        }
    }
}

# ----------------------------------------------------------
# 最终环境体检
# ----------------------------------------------------------
Write-Host ""
Write-Host "==================== 安装完成，执行环境体检 ====================" -ForegroundColor Cyan
$cad2suExe = Join-Path $AppDir ".venv\Scripts\cad2su.exe"
if (Test-Path $cad2suExe) {
    & $cad2suExe --workspace $InstallRoot doctor
}
Write-Host ""
Write-Host "接下来只需 2 步即可开始用：" -ForegroundColor Green
Write-Host "  1. 打开 SketchUp（2022+），在菜单【扩展程序 -> CAD2SU 建模桥接 -> 设置工作区目录】选择：" -ForegroundColor White
Write-Host "     $InstallRoot" -ForegroundColor Cyan
Write-Host "  2. 把图纸 (.dwg / .dxf) 放进 input\ 文件夹，在 AI 客户端里直接发话开始建模！" -ForegroundColor White
