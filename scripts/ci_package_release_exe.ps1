# Rename dist/Integral.exe and write SHA256SUMS for release upload.
param(
    [Parameter(Mandatory = $true)][string]$AppVersion
)

$ErrorActionPreference = "Stop"
$src = "dist/Integral.exe"
if (-not (Test-Path -LiteralPath $src)) {
    Write-Error "Missing $src"
    exit 1
}

$destName = "Integral-v$AppVersion.exe"
$dest = Join-Path "dist" $destName
Copy-Item -LiteralPath $src -Destination $dest -Force

python scripts\write_release_sha256sums.py $dest
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

Write-Host "Release package: $destName"
Write-Host "SHA256SUMS written beside release exe."
