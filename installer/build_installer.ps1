$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

$ErrorActionPreference = "Continue"
python -c "import PyInstaller" 2>$null | Out-Null
$hasPyInstaller = ($LASTEXITCODE -eq 0)
$ErrorActionPreference = "Stop"

if (-not $hasPyInstaller) {
  Write-Host "Installing PyInstaller..."
  python -m pip install --quiet pyinstaller
}

New-Item -ItemType Directory -Force -Path "$root\dist-installer" | Out-Null

pyinstaller --noconfirm --clean --onefile --noconsole `
  --name RawFrame `
  --icon "$root\app\rawframe.ico" `
  --add-data "$root\app\rawframe.ico;." `
  --add-data "$root\app\assets;assets" `
  --paths "$root\app" `
  "$root\app\RawFrame.pyw"

$iscc = "C:\Users\vlxr-\Tools\InnoSetup6\ISCC.exe"
if (Test-Path $iscc) {
  & $iscc "$PSScriptRoot\RawFrame.iss"
} else {
  Write-Warning "Inno Setup ISCC.exe not found at $iscc - built standalone dist\RawFrame.exe only."
}

Write-Host "Done! Artifacts in $root\dist and $root\dist-installer"
