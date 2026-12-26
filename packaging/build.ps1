# Builds dist\Podcable\Podcable.exe and dist\Podcable-Setup.exe. Needs uv and Inno Setup 6.
$ErrorActionPreference = 'Stop'
Set-Location (Split-Path $PSScriptRoot)

uv run pyinstaller --noconfirm --clean --windowed --name Podcable --icon ..\podcable\icon.ico `
    --add-data '..\podcable\window.html;podcable' --add-data '..\podcable\icon.ico;podcable' --specpath build --paths . `
    packaging\launcher.py
if ($LASTEXITCODE) { throw 'PyInstaller failed' }

# The licences of everything inside the exe travel with it.
$licences = New-Item -ItemType Directory -Force dist\Podcable\licenses
Copy-Item LICENSE $licences
Copy-Item (Join-Path (uv run python -c 'import sys; print(sys.base_prefix)') 'LICENSE.txt') (Join-Path $licences 'Python.txt')
foreach ($package in Get-ChildItem .venv\Lib\site-packages -Directory -Filter *.dist-info) {
    $files = Get-ChildItem $package.FullName -Recurse -File | Where-Object { $_.Name -match '^(LICEN[CS]E|COPYING|NOTICE)' }
    if ($files) { Copy-Item $files.FullName (New-Item -ItemType Directory -Force (Join-Path $licences ($package.Name -replace '\.dist-info$'))) }
}

# VB-CABLE, unchanged as its licence asks. A new package needs a new hash.
$cable = 'build\vbcable'
if (-not (Test-Path $cable)) {
    Invoke-WebRequest https://download.vb-audio.com/Download_CABLE/VBCABLE_Driver_Pack46.zip -OutFile build\vbcable.zip -UseBasicParsing
    if ((Get-FileHash build\vbcable.zip).Hash -ne 'BC44E8974191A5A2427D6C979E2DAB08DBB09925F3F435DFA2F0BA3E45B6EB90') { throw 'VB-CABLE changed' }
    Expand-Archive build\vbcable.zip $cable
}

$iscc = @("$env:LOCALAPPDATA\Programs\Inno Setup 6", "${env:ProgramFiles(x86)}\Inno Setup 6") |
    ForEach-Object { Join-Path $_ 'ISCC.exe' } | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $iscc) { throw 'Inno Setup 6 is missing: winget install JRSoftware.InnoSetup' }
& $iscc /Qp "/DVersion=$(uv version --short)" packaging\podcable.iss
if ($LASTEXITCODE) { throw 'Inno Setup failed' }
