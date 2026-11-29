# Builds the Windows release zip with Nuitka: Python compiled to C, a normal folder app (no self-extracting exe).
# --include-package-data=winrt: pywinrt reads _table.pywinrt files beside its modules at import.
# Usage: .\build.ps1   ->   dist\vr-streaming-hotspot-<version>-windows-x64.zip
# no $ErrorActionPreference = 'Stop': PowerShell 5.1 treats uv/Nuitka progress on stderr as errors. Exit codes are checked instead.
Set-Location $PSScriptRoot
$version = (Select-String pyproject.toml -Pattern '^version = "(.+)"').Matches[0].Groups[1].Value
$out = "build\nuitka"
Remove-Item $out, dist -Recurse -Force -ErrorAction SilentlyContinue

uv build  # wheel + sdist into dist\
if ($LASTEXITCODE) { throw 'uv build failed' }
uv run --with nuitka --with ordered-set python -m nuitka `
  --standalone `
  --assume-yes-for-downloads `
  --enable-plugin=tk-inter `
  --include-package=winrt `
  --include-package-data=winrt `
  --windows-console-mode=attach `
  --output-dir=$out `
  --output-filename=vr-hotspot.exe `
  --company-name="vr-streaming-hotspot" `
  --product-name="VR Streaming Hotspot" `
  --file-description="Windows hotspot locked to 5/6 GHz for VR streaming" `
  --file-version=$version --product-version=$version `
  src\vr_hotspot\__main__.py
if ($LASTEXITCODE) { throw "Nuitka failed" }

$app = "$out\vr-streaming-hotspot"
Rename-Item "$out\__main__.dist" "vr-streaming-hotspot"
Copy-Item README.md $app
Remove-Item dist\.gitignore -ErrorAction SilentlyContinue
Compress-Archive $app "dist\vr-streaming-hotspot-$version-windows-x64.zip"
Get-ChildItem dist | Select-Object Name, Length
