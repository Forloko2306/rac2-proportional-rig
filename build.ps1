# Builds the mod's DLL in the folder "build".
param(
    [Parameter(Mandatory)][string]$Zig,
    [Parameter(Mandatory)][string]$Sdk
)
$ErrorActionPreference = 'Stop'
$include = Join-Path $Sdk 'include'
if (-not (Test-Path (Join-Path $include 'openrac'))) { throw "The SDK's include folder was not found in $Sdk." }
$manifest = Get-Content (Join-Path $PSScriptRoot 'openrac-mod.json') -Raw -Encoding UTF8 | ConvertFrom-Json
$output = Join-Path (Join-Path $PSScriptRoot 'build') $manifest.plugin.'windows-x86_64'
New-Item -ItemType Directory -Force (Split-Path $output) | Out-Null
# The compiler's warnings are no reason to stop: its exit code tells whether it worked.
$ErrorActionPreference = 'Continue'
& $Zig c++ -target x86_64-windows-gnu -std=c++20 -O2 -Wall -Wextra -shared -s -DOPENRAC_MOD_TARGET_MINOR=42 -I $include (Join-Path $PSScriptRoot 'proportional-rig.cpp') -o $output
if ($LASTEXITCODE -ne 0) { Write-Host 'The build failed.'; exit 1 }
Get-ChildItem (Split-Path $output) -File | Where-Object { $_.Extension -in '.lib', '.pdb' } | Remove-Item
Write-Host "Built $($manifest.id) $($manifest.version)."
exit 0
