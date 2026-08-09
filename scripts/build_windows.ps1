param(
    [switch]$SkipTests
)

$ErrorActionPreference = "Stop"
$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$venvPython = Join-Path $repoRoot ".venv\Scripts\python.exe"
$python = if (Test-Path -LiteralPath $venvPython) { $venvPython } else { "python" }
$dataDirectory = Join-Path $repoRoot "data"
$templateFiles = @(Get-ChildItem -LiteralPath $dataDirectory -Filter "*.xlsx" -File)

if ($templateFiles.Count -ne 1) {
    throw "Expected exactly one XLSX template in: $dataDirectory"
}

if (-not $SkipTests) {
    & $python -m unittest discover -s (Join-Path $repoRoot "app\tests") -v
    if ($LASTEXITCODE -ne 0) {
        throw "Unit tests failed."
    }
    & $python (Join-Path $repoRoot "scripts\smoke_test_excel_export.py")
    if ($LASTEXITCODE -ne 0) {
        throw "Excel export smoke test failed."
    }
}

$releaseRoot = Join-Path $repoRoot "outputs\release"
$workRoot = Join-Path $repoRoot "outputs\pyinstaller-build"
$specRoot = Join-Path $repoRoot "outputs\pyinstaller-spec"
$entryPoint = Join-Path $repoRoot "app\main.py"

& $python -m PyInstaller `
    --noconfirm `
    --clean `
    --windowed `
    --onedir `
    --name PhanMemXuatKho `
    --distpath $releaseRoot `
    --workpath $workRoot `
    --specpath $specRoot `
    --add-data "$repoRoot\app\resources;app\resources" `
    --add-data "$repoRoot\data;data" `
    --collect-all pillow_heif `
    --hidden-import win32cred `
    --exclude-module win32com `
    --exclude-module pythoncom `
    $entryPoint

if ($LASTEXITCODE -ne 0) {
    throw "PyInstaller build failed."
}

$appDirectory = Join-Path $releaseRoot "PhanMemXuatKho"
$zipPath = Join-Path $repoRoot "outputs\PhanMemXuatKho-portable.zip"
if (-not (Test-Path -LiteralPath $appDirectory)) {
    throw "Distributable directory was not created: $appDirectory"
}
if (Test-Path -LiteralPath $zipPath) {
    Remove-Item -LiteralPath $zipPath -Force
}
Compress-Archive `
    -LiteralPath $appDirectory `
    -DestinationPath $zipPath `
    -CompressionLevel Optimal

Write-Output "Artifact: $zipPath"
