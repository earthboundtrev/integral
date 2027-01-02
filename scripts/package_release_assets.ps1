# Package dist/Integral.exe for GitHub Releases (versioned rename + SHA256SUMS).
# Run after: .\build-onefile.ps1
param(
    [string]$AppVersion = ""
)

$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot\..

$src = "dist\Integral.exe"
if (-not (Test-Path -LiteralPath $src)) {
    Write-Error "Missing $src — run .\build-onefile.ps1 first."
    exit 1
}

if (-not $AppVersion) {
    $pathsText = Get-Content -Path paths.py -Raw -Encoding UTF8
    if ($pathsText -notmatch 'APP_VERSION\s*=\s*"([^"]+)"') {
        Write-Error "Could not parse APP_VERSION from paths.py."
        exit 1
    }
    $AppVersion = $Matches[1]
}

$destName = "Integral-v$AppVersion.exe"
$dest = Join-Path "dist" $destName
Copy-Item -LiteralPath $src -Destination $dest -Force

python scripts\write_release_sha256sums.py $dest
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

Write-Host "Release assets in dist\:"
Write-Host "  $destName"
Write-Host "  SHA256SUMS"
Write-Host "Upload both to the GitHub Release for tag v$AppVersion (do not commit them)."