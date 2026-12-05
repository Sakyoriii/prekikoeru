param(
    [string]$Version = "2.1.0",
    [string]$Root = "",
    [string]$Python = "",
    [switch]$SkipUninstaller
)

$ErrorActionPreference = "Stop"
$csc = "C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe"
if (-not (Test-Path $csc)) { $csc = "C:\Windows\Microsoft.NET\Framework\v4.0.30319\csc.exe" }
if (-not (Test-Path $csc)) { throw "找不到 csc.exe（需要 .NET Framework 4.x）" }

if (-not $Root) { $Root = Split-Path -Parent $PSScriptRoot }
if (-not $Python) {
    if ($env:PK_PYTHON) {
        $Python = $env:PK_PYTHON
    } else {
        $venv = Join-Path (Split-Path -Parent $Root) "_progtest\qtvenv2\Scripts\python.exe"
        $Python = if (Test-Path $venv) { $venv } else { "python" }
    }
}
if (-not (Test-Path $Python) -and $Python -ne "python") { $Python = "python" }

$dist = Join-Path $Root "dist\prekikoeru"
$release = Join-Path $Root "dist\release"
$installerDir = Join-Path $Root "packaging\installer"
$icon = Join-Path $Root "packaging\icon.ico"
$payload = Join-Path $Root "dist\payload.zip"
$setupName = "prekikoeru-V$Version-win64-setup.exe"
$portableName = "prekikoeru-V$Version-win64-portable.zip"
$setupPath = Join-Path $release $setupName
$portablePath = Join-Path $release $portableName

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

# 2) payload.zip（内嵌进 setup.exe，含 uninstall.exe）与 portable.zip（顶层带 prekikoeru/ 目录，排除 uninstall.exe）
if (Test-Path $payload) { Remove-Item $payload -Force }
& $Python -c @"
import zipfile
from pathlib import Path
src = Path(r'$dist')
def pack(out_path, compresslevel, prefix='', exclude=()):
    n = 0
    skip = {x.lower() for x in exclude}
    with zipfile.ZipFile(out_path, 'w', zipfile.ZIP_DEFLATED, compresslevel=compresslevel) as z:
        for p in sorted(src.rglob('*')):
            rel = p.relative_to(src)
            if p.is_dir() or rel.parts[:1] == ('data',) or p.suffix.lower() == '.md':
                continue
            if rel.as_posix().lower() in skip:
                continue
            arcname = f'{prefix}/{rel.as_posix()}' if prefix else rel.as_posix()
            z.write(p, arcname); n += 1
    return n, out_path.stat().st_size
n, size = pack(Path(r'$payload'), 6, exclude=('.install-manifest.txt',))
print('payload', n, 'files', round(size / 1024 / 1024, 1), 'MB')
n, size = pack(Path(r'$portablePath'), 5, prefix='prekikoeru', exclude=('uninstall.exe', '.install-manifest.txt'))
print('portable', n, 'files', round(size / 1024 / 1024, 1), 'MB')
"@
if ($LASTEXITCODE -ne 0) { throw "payload/portable 生成失败" }

# 3) setup.exe：内嵌 payload，图标同 app
& $csc /nologo /codepage:65001 /target:winexe /out:$setupPath "/win32icon:$icon" `
    "/resource:$payload,payload.zip" `
    /r:System.dll /r:System.Windows.Forms.dll /r:System.Drawing.dll `
    /r:System.IO.Compression.dll /r:System.IO.Compression.FileSystem.dll /r:System.Core.dll `
    (Join-Path $installerDir "Installer.cs")
if ($LASTEXITCODE -ne 0) { throw "安装程序编译失败" }

# 4) 收尾：哈希清单 + 删除中间 payload
$lines = @()
foreach ($f in @($setupPath, $portablePath)) {
    $h = (Get-FileHash $f -Algorithm SHA256).Hash.ToLower()
    $lines += "$h  $(Split-Path -Leaf $f)"
}
$lines | Set-Content (Join-Path $release "SHA256SUMS.txt") -Encoding ASCII
Remove-Item $payload -Force

Write-Host ""
foreach ($f in @($setupPath, $portablePath)) {
    $size = [math]::Round((Get-Item $f).Length / 1MB, 2)
    Write-Host ("OK  {0}  {1} MB" -f $f, $size)
}
