# Update desktop app version in the files Tauri reads.
# Usage: .\scripts\bump-version.ps1 -Version 0.1.2
param([Parameter(Mandatory = $true)][string]$Version)
$ErrorActionPreference = "Stop"
if ($Version -notmatch '^\d+\.\d+\.\d+([\-+].+)?$') { throw "Invalid version: $Version" }
$appDir = Split-Path -Parent $PSScriptRoot

$pkgPath = Join-Path $appDir "package.json"
$pkg = Get-Content $pkgPath -Raw | ConvertFrom-Json
$pkg.version = $Version
[System.IO.File]::WriteAllText($pkgPath, ($pkg | ConvertTo-Json -Depth 20) + "`n", [System.Text.UTF8Encoding]::new($false))

$lockPath = Join-Path $appDir "package-lock.json"
$lock = Get-Content $lockPath -Raw | ConvertFrom-Json -AsHashtable
$lock.version = $Version
if ($lock.packages -and $lock.packages.ContainsKey('')) { $lock.packages[''].version = $Version }
[System.IO.File]::WriteAllText($lockPath, ($lock | ConvertTo-Json -Depth 30) + "`n", [System.Text.UTF8Encoding]::new($false))

$confPath = Join-Path $appDir "src-tauri\tauri.conf.json"
$conf = Get-Content $confPath -Raw | ConvertFrom-Json
$conf.version = $Version
[System.IO.File]::WriteAllText($confPath, ($conf | ConvertTo-Json -Depth 30) + "`n", [System.Text.UTF8Encoding]::new($false))

$cargoPath = Join-Path $appDir "src-tauri\Cargo.toml"
$cargo = Get-Content $cargoPath -Raw
$cargo = [regex]::Replace($cargo, '(?m)^version = "[^"]+"', "version = `"$Version`"", 1)
[System.IO.File]::WriteAllText($cargoPath, $cargo, [System.Text.UTF8Encoding]::new($false))

Write-Host "[release] Desktop version is now $Version (package.json / package-lock.json / tauri.conf.json / Cargo.toml)"