<#
.SYNOPSIS
  Non-interactive, idempotent one-command deployer for ANY AI Agent (Antigravity, Codex, Claude Code, Cursor, Windsurf).
.DESCRIPTION
  1. Ensures `uv` is installed and syncs Python 3.12 virtualenv for `cad2su`.
  2. Builds `dist/cad2su_bridge.rbz` and auto-installs it into EVERY detected SketchUp 2022~2027+ Plugins folder.
  3. Optionally installs free ODA File Converter (for automatic .dwg -> .dxf conversion).
  4. Generates ready-to-use MCP configuration JSON with exact local paths.
  5. Optionally installs the Antigravity Plugin bundle into %USERPROFILE%\.gemini\config\plugins\cad2su.
  6. Runs `cad2su doctor` and prints a machine-readable JSON report.
#>
param(
    [string]$WorkspaceDir = "",
    [switch]$InstallODA = $true,
    [switch]$InstallAntigravityPlugin = $true
)

$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
if ([string]::IsNullOrWhiteSpace($WorkspaceDir)) {
    $WorkspaceDir = $RepoRoot
} else {
    if (-not (Test-Path $WorkspaceDir)) { New-Item -ItemType Directory -Path $WorkspaceDir -Force | Out-Null }
    $WorkspaceDir = (Resolve-Path $WorkspaceDir).Path
}

foreach ($sub in @("input", "data", "jobs", "results", "reports", "logs")) {
    $p = Join-Path $WorkspaceDir $sub
    if (-not (Test-Path $p)) { New-Item -ItemType Directory -Path $p -Force | Out-Null }
}

$log = @()

# 1. Ensure uv
$uvExe = $null
$uvCmd = Get-Command uv -ErrorAction SilentlyContinue
if ($uvCmd) {
    $uvExe = $uvCmd.Source
} elseif (Test-Path (Join-Path $env:USERPROFILE ".local\bin\uv.exe")) {
    $uvExe = (Join-Path $env:USERPROFILE ".local\bin\uv.exe")
} else {
    $log += "Installing uv..."
    try {
        winget install -e --id astral-sh.uv --accept-source-agreements --accept-package-agreements --silent | Out-Null
    } catch {
        powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex" | Out-Null
    }
    if (Test-Path (Join-Path $env:USERPROFILE ".local\bin\uv.exe")) {
        $uvExe = (Join-Path $env:USERPROFILE ".local\bin\uv.exe")
    } else {
        $uvExe = (Get-Command uv -ErrorAction Stop).Source
    }
}
$log += "uv ready: $uvExe"

# 2. Sync Python 3.12 virtualenv
Push-Location $RepoRoot
try {
    & $uvExe sync --python 3.12 | Out-Null
} finally {
    Pop-Location
}
$cad2suExe = Join-Path $RepoRoot ".venv\Scripts\cad2su.exe"
$log += "Python venv synced: $cad2suExe"

# 3. Package .rbz and auto-deploy into ALL SketchUp 2022+ Plugins directories
$rbzPath = Join-Path $RepoRoot "dist\cad2su_bridge.rbz"
& $cad2suExe --workspace $WorkspaceDir package-rbz --out $rbzPath | Out-Null

Add-Type -AssemblyName System.IO.Compression.FileSystem
$installedSu = @()
$suBase = Join-Path $env:APPDATA "SketchUp"
if (Test-Path $suBase) {
    $suDirs = Get-ChildItem $suBase -Directory -ErrorAction SilentlyContinue | Where-Object { $_.Name -match "^SketchUp\s+(\d{4})$" }
    foreach ($d in $suDirs) {
        $year = [int]$Matches[1]
        if ($year -lt 2022) { continue }
        $pluginsDir = Join-Path $d.FullName "SketchUp\Plugins"
        if (-not (Test-Path $pluginsDir)) { New-Item -ItemType Directory -Path $pluginsDir -Force | Out-Null }
        $zip = [System.IO.Compression.ZipFile]::OpenRead($rbzPath)
        try {
            foreach ($entry in $zip.Entries) {
                $destPath = Join-Path $pluginsDir $entry.FullName
                if ($entry.FullName.EndsWith("/") -or $entry.FullName.EndsWith("\")) {
                    New-Item -ItemType Directory -Path $destPath -Force | Out-Null
                } else {
                    $destParent = Split-Path $destPath -Parent
                    if (-not (Test-Path $destParent)) { New-Item -ItemType Directory -Path $destParent -Force | Out-Null }
                    [System.IO.Compression.ZipFileExtensions]::ExtractToFile($entry, $destPath, $true)
                }
            }
        } finally {
            $zip.Dispose()
        }
        $installedSu += $d.Name
    }
}
$log += "Deployed SketchUp bridge to: $($installedSu -join ', ')"

# 4. Optional ODA File Converter install (for automatic .dwg -> .dxf)
$odaExe = Get-ChildItem "C:\Program Files\ODA", "C:\Program Files (x86)\ODA" -Recurse -Filter "ODAFileConverter.exe" -ErrorAction SilentlyContinue | Select-Object -First 1
if (-not $odaExe -and $InstallODA) {
    $log += "Installing ODA File Converter via winget..."
    try {
        winget install -e --id ODA.ODAFileConverter --accept-source-agreements --accept-package-agreements | Out-Null
        $odaExe = Get-ChildItem "C:\Program Files\ODA", "C:\Program Files (x86)\ODA" -Recurse -Filter "ODAFileConverter.exe" -ErrorAction SilentlyContinue | Select-Object -First 1
    } catch {
        $log += "ODA install skipped or failed (ASCII DXF still works): $($_.Exception.Message)"
    }
}

# 5. Generate ready-to-use MCP config JSON
$repoForward = $RepoRoot -replace "\\", "/"
$wsForward = $WorkspaceDir -replace "\\", "/"
$mcpObj = @{
    mcpServers = @{
        cad2su = @{
            command = $uvExe
            args    = @("--directory", $repoForward, "run", "cad2su-mcp")
            env     = @{
                CAD2SU_WORKSPACE = $wsForward
            }
        }
    }
}
$mcpJson = $mcpObj | ConvertTo-Json -Depth 6
$mcpOutFile = Join-Path $WorkspaceDir "cad2su_mcp_ready.json"
[System.IO.File]::WriteAllText($mcpOutFile, $mcpJson, [System.Text.Encoding]::UTF8)

# 6. Optional Antigravity Plugin install
$agyPluginInstalled = $null
if ($InstallAntigravityPlugin) {
    $agyConfigDir = Join-Path $env:USERPROFILE ".gemini\config"
    $pluginSrc = Join-Path $RepoRoot "release_assets\plugin"
    if ((Test-Path $agyConfigDir) -and (Test-Path $pluginSrc)) {
        $targetPlugin = Join-Path $agyConfigDir "plugins\cad2su"
        if (Test-Path $targetPlugin) { Remove-Item $targetPlugin -Recurse -Force }
        Copy-Item $pluginSrc $targetPlugin -Recurse -Force
        # Sync latest SKILL.md and personalized mcp_config.json
        $destSkill = Join-Path $targetPlugin "skills\cad-to-sketchup\SKILL.md"
        New-Item -ItemType Directory -Path (Split-Path $destSkill -Parent) -Force | Out-Null
        Copy-Item (Join-Path $RepoRoot "skills\cad-to-sketchup\SKILL.md") $destSkill -Force
        [System.IO.File]::WriteAllText((Join-Path $targetPlugin "mcp_config.json"), $mcpJson, [System.Text.Encoding]::UTF8)
        $agyPluginInstalled = $targetPlugin
    }
}

# 7. Run doctor and emit unified JSON result
$doctorRaw = & $cad2suExe --workspace $WorkspaceDir doctor | Out-String
$doctorObj = $doctorRaw | ConvertFrom-Json

$summary = @{
    status                     = "ok"
    repo_root                  = $RepoRoot
    workspace_dir              = $WorkspaceDir
    uv_exe                     = $uvExe
    rbz_path                   = $rbzPath
    sketchup_versions_deployed = $installedSu
    oda_converter              = if ($odaExe) { $odaExe.FullName } else { $null }
    mcp_config_file            = $mcpOutFile
    mcp_config                 = $mcpObj
    antigravity_plugin_dir     = $agyPluginInstalled
    skill_path                 = (Join-Path $RepoRoot "skills\cad-to-sketchup\SKILL.md")
    doctor                     = $doctorObj
    steps_log                  = $log
}
$summary | ConvertTo-Json -Depth 8
