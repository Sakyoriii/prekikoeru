Add-Type -AssemblyName System.Drawing
$targets = @(
  @{ Exe = "H:\prekikoeru\prekikoeru.exe"; Out = "H:\dsh_workspace\prekikoeru-next-v2\tests\manual\run\icon-target.png" },
  @{ Exe = "H:\dsh_workspace\prekikoeru-next-v2\dist\prekikoeru\prekikoeru.exe"; Out = "H:\dsh_workspace\prekikoeru-next-v2\tests\manual\run\icon-v2.png" }
)
foreach ($t in $targets) {
  if (Test-Path $t.Exe) {
    $icon = [System.Drawing.Icon]::ExtractAssociatedIcon($t.Exe)
    $bmp = $icon.ToBitmap()
    $bmp.Save($t.Out, [System.Drawing.Imaging.ImageFormat]::Png)
    Write-Host "$($t.Exe) -> $($t.Out) $($bmp.Width)x$($bmp.Height)"
  }
}
$ico = New-Object System.Drawing.Icon("H:\dsh_workspace\prekikoeru-next-v2\packaging\icon.ico")
$bmp2 = $ico.ToBitmap()
$bmp2.Save("H:\dsh_workspace\prekikoeru-next-v2\tests\manual\run\icon-source.png", [System.Drawing.Imaging.ImageFormat]::Png)
Write-Host "source icon $($bmp2.Width)x$($bmp2.Height)"
