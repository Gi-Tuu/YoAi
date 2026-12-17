# Build YoAi release installers, and optionally Authenticode-sign them.
#
# Signing is opt-in because a trusted code-signing certificate costs money.
# Provide one of:
#   $env:YOAI_SIGN_PFX = "C:\path\cert.pfx"; $env:YOAI_SIGN_PASSWORD = "..."
#   $env:YOAI_SIGN_THUMBPRINT = "<cert thumbprint from cert store>"
# Optional timestamp server:
#   $env:YOAI_SIGN_TIMESTAMP = "http://timestamp.digicert.com"
#
# Without a certificate the build still succeeds; installers are simply unsigned.
param([switch]$NoBuild)
$ErrorActionPreference = "Stop"
$appDir = Split-Path -Parent $PSScriptRoot
$repo = Split-Path -Parent (Split-Path -Parent $appDir)

if (-not $NoBuild) {
  if (-not $env:TAURI_SIGNING_PRIVATE_KEY) {
    $defaultUpdaterKey = Join-Path $env:USERPROFILE ".yoai\updater.key"
    if (Test-Path $defaultUpdaterKey) {
      $env:TAURI_SIGNING_PRIVATE_KEY = (Resolve-Path $defaultUpdaterKey).Path
    }
  }
  & (Join-Path $PSScriptRoot "build-env.ps1")
  Push-Location $appDir
  try {
    npm run tauri build
    if ($LASTEXITCODE -ne 0) { throw "tauri build failed ($LASTEXITCODE)" }
  } finally { Pop-Location }
}

$bundle = Join-Path $appDir "src-tauri\target\release\bundle"
$targets = @(
  (Join-Path $appDir "src-tauri\target\release\yoai-desktop-tauri.exe"),
  (Join-Path $bundle "nsis\YoAi_0.1.0_x64-setup.exe"),
  (Join-Path $bundle "msi\YoAi_0.1.0_x64_en-US.msi")
) | Where-Object { Test-Path $_ }

$signtool = $null
$cmd = Get-Command signtool.exe -ErrorAction SilentlyContinue
if ($cmd) { $signtool = $cmd.Source }
if (-not $signtool) {
  $kits = Join-Path ${env:ProgramFiles(x86)} "Windows Kits\10\bin"
  if (Test-Path $kits) {
    $signtool = Get-ChildItem $kits -Recurse -Filter signtool.exe -ErrorAction SilentlyContinue |
      Where-Object { $_.FullName -match "\\x64\\" } |
      Sort-Object FullName -Descending | Select-Object -First 1 -ExpandProperty FullName
  }
}

$pfx = $env:YOAI_SIGN_PFX
$thumb = $env:YOAI_SIGN_THUMBPRINT
if (-not $signtool -or (-not $pfx -and -not $thumb)) {
  Write-Host "[release] No signing certificate/signtool configured; installers will remain unsigned."
  Write-Host "[release] Set YOAI_SIGN_PFX + YOAI_SIGN_PASSWORD or YOAI_SIGN_THUMBPRINT to sign."
  exit 0
}

$ts = if ($env:YOAI_SIGN_TIMESTAMP) { $env:YOAI_SIGN_TIMESTAMP } else { "http://timestamp.digicert.com" }
foreach ($file in $targets) {
  $signArgs = @("sign", "/fd", "sha256", "/tr", $ts, "/td", "sha256")
  if ($pfx) {
    $signArgs += @("/f", $pfx)
    if ($env:YOAI_SIGN_PASSWORD) { $signArgs += @("/p", $env:YOAI_SIGN_PASSWORD) }
  } else {
    $signArgs += @("/sha1", $thumb)
  }
  $signArgs += $file
  Write-Host "[release] Signing $file"
  & $signtool @signArgs
  if ($LASTEXITCODE -ne 0) { throw "signtool failed for $file ($LASTEXITCODE)" }
}
Write-Host "[release] Signed $($targets.Count) file(s)."