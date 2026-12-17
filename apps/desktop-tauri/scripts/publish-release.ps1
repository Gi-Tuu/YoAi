# Build, sign updater artifacts and publish a GitHub Release for YoAi.
#
# Updater signing (minisign) is free; the installer itself remains Authenticode-unsigned
# unless YOAI_SIGN_PFX / YOAI_SIGN_THUMBPRINT is configured for build-release.ps1.
#
# Usage:
#   .\scripts\publish-release.ps1 -Notes "修复了若干问题"
#   .\scripts\publish-release.ps1 -SkipBuild -NotesFile .\release-notes.md
param(
  [string]$Version = "",
  [string]$Notes = "",
  [string]$NotesFile = "",
  [string]$Repo = "Gi-Tuu/YoAi",
  [switch]$SkipBuild,
  [switch]$AllowDirty,
  [switch]$MoveTag
)
$ErrorActionPreference = "Stop"
$appDir = Split-Path -Parent $PSScriptRoot
$repoRoot = Split-Path -Parent (Split-Path -Parent $appDir)

$conf = Get-Content (Join-Path $appDir "src-tauri\tauri.conf.json") -Raw | ConvertFrom-Json
if (-not $Version) { $Version = [string]$conf.version }
if ($Version -notmatch '^\d+\.\d+\.\d+([\-+].+)?$') { throw "Invalid version: $Version" }
$tag = "v$Version"

if (-not (Get-Command gh -ErrorAction SilentlyContinue)) { throw "GitHub CLI (gh) is required" }
& gh auth status *> $null
if ($LASTEXITCODE -ne 0) { throw "gh is not logged in. Run: gh auth login" }

if (-not $AllowDirty) {
  Push-Location $repoRoot
  try {
    $dirty = git status --porcelain --untracked-files=no
    if ($dirty) { throw "Working tree has uncommitted changes. Commit first or pass -AllowDirty." }
  } finally { Pop-Location }
}

if (-not $SkipBuild) {
  & (Join-Path $PSScriptRoot "build-release.ps1")
  if ($LASTEXITCODE -ne 0) { throw "build-release.ps1 failed ($LASTEXITCODE)" }
}

$bundle = Join-Path $appDir "src-tauri\target\release\bundle"
$nsisExe = Join-Path $bundle "nsis\YoAi_${Version}_x64-setup.exe"
$nsisSigPath = "$nsisExe.sig"
$msiExe = Join-Path $bundle "msi\YoAi_${Version}_x64_en-US.msi"
$msiSigPath = "$msiExe.sig"
foreach ($required in @($nsisExe, $nsisSigPath, $msiExe, $msiSigPath)) {
  if (-not (Test-Path -LiteralPath $required)) {
    throw "Missing updater artifact: $required. Build with TAURI_SIGNING_PRIVATE_KEY set."
  }
}

$nsisName = Split-Path -Leaf $nsisExe
$msiName = Split-Path -Leaf $msiExe
$baseUrl = "https://github.com/$Repo/releases/download/$tag"
$nsisEntry = [ordered]@{
  signature = (Get-Content -LiteralPath $nsisSigPath -Raw).Trim()
  url = "$baseUrl/$nsisName"
}
$msiEntry = [ordered]@{
  signature = (Get-Content -LiteralPath $msiSigPath -Raw).Trim()
  url = "$baseUrl/$msiName"
}

if ($NotesFile) {
  if (-not (Test-Path -LiteralPath $NotesFile)) { throw "Notes file not found: $NotesFile" }
  $NoteFilePath = (Resolve-Path -LiteralPath $NotesFile).Path
} else {
  $NoteFilePath = Join-Path $bundle "release-notes-$Version.md"
  if (-not $Notes) { $Notes = "YoAi $Version" }
  [System.IO.File]::WriteAllText($NoteFilePath, $Notes, [System.Text.UTF8Encoding]::new($false))
}

$latest = [ordered]@{
  version = $Version
  notes = if ($NotesFile) { (Get-Content -LiteralPath $NoteFilePath -Raw).Trim() } else { $Notes }
  pub_date = (Get-Date).ToUniversalTime().ToString("yyyy-MM-ddTHH:mm:ssZ")
  platforms = [ordered]@{
    "windows-x86_64" = $nsisEntry
    "windows-x86_64-nsis" = $nsisEntry
    "windows-x86_64-msi" = $msiEntry
  }
}
$latestPath = Join-Path $bundle "latest.json"
[System.IO.File]::WriteAllText(
  $latestPath,
  ($latest | ConvertTo-Json -Depth 6),
  [System.Text.UTF8Encoding]::new($false)
)

$checksumPath = Join-Path $bundle "SHA256SUMS.txt"
$lines = foreach ($f in @($nsisExe, $msiExe)) {
  $hash = (Get-FileHash -LiteralPath $f -Algorithm SHA256).Hash.ToLowerInvariant()
  "$hash  $(Split-Path -Leaf $f)"
}
[System.IO.File]::WriteAllText($checksumPath, (($lines -join "`n") + "`n"), [System.Text.UTF8Encoding]::new($false))

Write-Host "[release] Latest manifest: $latestPath"
Get-Content -LiteralPath $latestPath

Push-Location $repoRoot
try {
  git rev-parse -q --verify "refs/tags/$tag" *> $null
  $localTag = ($LASTEXITCODE -eq 0)
  $head = (git rev-parse HEAD).Trim()
  if ($localTag) {
    $tagCommit = (git rev-list -n 1 $tag).Trim()
    if ($tagCommit -ne $head -and -not $MoveTag) {
      throw "Tag $tag already exists at $tagCommit, not HEAD ($head). Bump version or pass -MoveTag."
    }
  }
  if (-not $localTag -or $MoveTag) {
    if ($MoveTag) { git tag -f $tag HEAD } else { git tag $tag HEAD }
    if ($LASTEXITCODE -ne 0) { throw "git tag failed" }
  }
  if ($MoveTag) {
    git push -f origin "refs/tags/$tag"
    if ($LASTEXITCODE -ne 0) { throw "git force-push tag failed" }
  } else {
    $remoteTag = git ls-remote --tags origin "refs/tags/$tag" 2>$null
    if (-not $remoteTag) {
      git push origin "refs/tags/$tag"
      if ($LASTEXITCODE -ne 0) { throw "git push tag failed" }
    }
  }
} finally { Pop-Location }

$assets = @(
  $nsisExe,
  $nsisSigPath,
  $msiExe,
  $msiSigPath,
  $latestPath,
  $checksumPath
)

$existing = & gh release view $tag --repo $Repo 2>$null
if ($LASTEXITCODE -eq 0 -and $existing) {
  Write-Host "[release] Release $tag exists; uploading assets (clobber)"
  & gh release upload $tag @assets --repo $Repo --clobber
  if ($LASTEXITCODE -ne 0) { throw "gh release upload failed ($LASTEXITCODE)" }
  # 上传过程中断后重试可能留下 draft；draft 不能直接设为 latest，需先发布
  $isDraft = (& gh release view $tag --repo $Repo --json isDraft --jq .isDraft 2>$null)
  if ($isDraft -eq "true") {
    Write-Host "[release] Release $tag is a draft; publishing before marking latest"
    & gh release edit $tag --repo $Repo --draft=false
    if ($LASTEXITCODE -ne 0) { throw "gh release publish draft failed ($LASTEXITCODE)" }
  }
  & gh release edit $tag --repo $Repo --title "YoAi $tag" --notes-file $NoteFilePath --latest
  if ($LASTEXITCODE -ne 0) { throw "gh release edit failed ($LASTEXITCODE)" }
} else {
  Write-Host "[release] Creating release $tag"
  & gh release create $tag @assets --repo $Repo --title "YoAi $tag" --notes-file $NoteFilePath --verify-tag --latest
  if ($LASTEXITCODE -ne 0) { throw "gh release create failed ($LASTEXITCODE)" }
}

Write-Host "[release] Published: https://github.com/$Repo/releases/tag/$tag"
Write-Host "[release] Updater endpoint: https://github.com/$Repo/releases/latest/download/latest.json"