param(
    [string]$Python = "",
    [string]$Ui = ""
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$Workspace = Split-Path -Parent $Root

if (-not $Python) {
    $Python = Join-Path $Workspace "_progtest\\qtvenv2\\Scripts\\python.exe"
}
if (-not (Test-Path $Python)) {
    $Python = "python"
}
if (-not $Ui) {
    # V2.1 优先用自己的 web/dist；老布局再退回工作区 web/dist。
    $Ui = Join-Path $Root "web\\dist\\index.html"
    if (-not (Test-Path $Ui)) {
        $Ui = Join-Path $Workspace "web\\dist\\index.html"
    }
}
if (-not (Test-Path $Ui)) {
    throw "找不到前端产物：$Ui；先跑 web\\node_modules\\vite\\bin\\vite.js build"
}
$env:PK_UI = (Resolve-Path $Ui).Path

# 便携数据在 dist\\prekikoeru\\data，--clean 会删掉整个产物目录，先备份再恢复。
$DataDir = Join-Path $Root "dist\\prekikoeru\\data"
$DataBackup = $null
if (Test-Path $DataDir) {
    $DataBackup = Join-Path $Root ("dist\\_data_backup_" + (Get-Date -Format "yyyyMMddHHmmss"))
    Move-Item $DataDir $DataBackup
}

Push-Location $Root
try {
    & $Python -m PyInstaller --noconfirm --clean packaging\\prekikoeru-web.spec
    if ($LASTEXITCODE -ne 0) {
        throw "PyInstaller 失败，退出码 $LASTEXITCODE"
    }
    if ($DataBackup -and (Test-Path $DataBackup)) {
        $Target = Join-Path $Root "dist\\prekikoeru\\data"
        if (Test-Path $Target) {
            Remove-Item $Target -Recurse -Force
        }
        Move-Item $DataBackup $Target
        Write-Host "已恢复便携数据：$Target"
    }
    Write-Host "已生成：$Root\\dist\\prekikoeru\\prekikoeru.exe"
}
finally {
    Pop-Location
    if ($DataBackup -and (Test-Path $DataBackup)) {
        Write-Warning "构建失败，便携数据备份保留在：$DataBackup"
    }
}
