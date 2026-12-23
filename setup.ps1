# One-time setup for Docker on Windows:  powershell -ExecutionPolicy Bypass -File setup.ps1
# Makes .env and work\in, and copies this computer's fonts into fonts\system, where the container
# can read them. The copies stay on this computer: git and the Docker image both leave them out.
# Run it again after installing new fonts.
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
New-Item -ItemType Directory -Force work/in, fonts/system | Out-Null

$folders = @()
if ($env:WINDIR) { $folders += Join-Path $env:WINDIR "Fonts" }
if ($env:LOCALAPPDATA) { $folders += Join-Path $env:LOCALAPPDATA "Microsoft/Windows/Fonts" }
foreach ($d in $folders) {
    if (-not (Test-Path $d)) { continue }
    # files over 30 MB are emoji and large East Asian fonts
    Get-ChildItem $d -Recurse -File |
        Where-Object { $_.Extension -in ".ttf", ".otf", ".ttc" -and $_.Length -lt 30MB } |
        ForEach-Object {
            try { Copy-Item -LiteralPath $_.FullName -Destination fonts/system -Force }
            catch { Write-Host "Could not copy $($_.Name)" }
        }
}

$files = @(Get-ChildItem fonts/system -File)
Write-Host "Copied $($files.Count) font files into fonts\system."
if (-not ($files | Where-Object { $_.Name -like "arial*" })) {
    Write-Host "Arial was not among them. PDFs that name it without containing it will not pass veraPDF"
    Write-Host "until you install it and run this again."
}
Write-Host "Next: set your model endpoint in .env, then run: docker compose build"
