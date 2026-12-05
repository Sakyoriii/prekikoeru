param(
    [string]$Version = "2.1.0",
    [string]$Root = "",
    [switch]$SkipUninstaller
)

$ErrorActionPreference = "Stop"
$csc = "C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe"
if (-not (Test-Path $csc)) { $csc = "C:\Windows\Microsoft.NET\Framework\v4.0.30319\csc.exe" }
if (-not (Test-Path $csc)) { throw "找不到 csc.exe（需要 .NET Framework 4.x）" }

if (-not $Root) { $Root = Split-Path -Parent $PSScriptRoot }
$dist = Join-Path $Root "dist\prekikoeru"
$release = Join-Path $Root "dist\release"
$installerDir = Join-Path $Root "packaging\installer"
$icon = Join-Path $Root "packaging\icon.ico"
$payload = Join-Path $Root "dist\payload.zip"
$setupName = "prekikoeru-V$Version-win64-setup.exe"
$setupPath = Join-Path $release $setupName

if (-not (Test-Path (Join-Path $dist "prekikoeru.exe"))) {
    throw "找不到 $dist\prekikoeru.exe，先跑 packaging\build_web.ps1"
}
New-Item -ItemType Directory -Force $release | Out-Null

# 1) 卸载程序：放进 payload，安装后位于 <安装目录>\uninstall.exe
if (-not $SkipUninstaller) {
    $uninst = Join-Path $dist "uninstall.exe"
    & $csc /nologo /codepage:65001 /target:winexe /out:$uninst "/win32icon:$icon" `
        /r:System.dll /r:System.Windows.Forms.dll /r:System.Drawing.dll `
        (Join-Path $installerDir "Uninstaller.cs")
    if ($LASTEXITCODE -ne 0) { throw "卸载程序编译失败" }
    Write-Host "uninstall.exe -> $uninst"
}

# 2) payload.zip：程序文件，排除 data / 文档
if (Test-Path $payload) { Remove-Item $payload -Force }
& (Join-Path (Split-Path -Parent $Root) "_progtest\qtvenv2\Scripts\python.exe") -c @"
import zipfile
from pathlib import Path
src = Path(r'$dist')
out = Path(r'$payload')
n = 0
with zipfile.ZipFile(out, 'w', zipfile.ZIP_DEFLATED, compresslevel=6) as z:
    for p in sorted(src.rglob('*')):
        rel = p.relative_to(src)
        if p.is_dir() or rel.parts[:1] == ('data',) or p.suffix.lower() == '.md':
            continue
        z.write(p, rel.as_posix()); n += 1
print('payload', n, 'files', round(out.stat().st_size / 1024 / 1024, 1), 'MB')
"@
if ($LASTEXITCODE -ne 0) { throw "payload.zip 生成失败" }

# 3) setup.exe：内嵌 payload，图标同 app
& $csc /nologo /codepage:65001 /target:winexe /out:$setupPath "/win32icon:$icon" `
    "/resource:$payload,payload.zip" `
    /r:System.dll /r:System.Windows.Forms.dll /r:System.Drawing.dll `
    /r:System.IO.Compression.dll /r:System.IO.Compression.FileSystem.dll /r:System.Core.dll `
    (Join-Path $installerDir "Installer.cs")
if ($LASTEXITCODE -ne 0) { throw "安装程序编译失败" }

# 4) 收尾：哈希清单 + 删除中间 payload
$hash = (Get-FileHash $setupPath -Algorithm SHA256).Hash.ToLower()
"$hash  $setupName" | Set-Content (Join-Path $release "SHA256SUMS.txt") -Encoding ASCII
Remove-Item $payload -Force

$size = [math]::Round((Get-Item $setupPath).Length / 1MB, 2)
Write-Host ""
Write-Host "OK  $setupPath"
Write-Host "    $size MB  sha256=$hash"
