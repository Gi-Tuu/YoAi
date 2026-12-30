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

# Keep bundled Python packages in sync with current sources; otherwise installers can
# ship a stale yoai/yai_core snapshot even though the portable build uses repo sources.
function Sync-BundledPackage([string]$Source, [string]$Dest, [string]$Label) {
  if (-not (Test-Path -LiteralPath $Source)) { return $false }
  for ($attempt = 1; $attempt -le 5; $attempt++) {
    try {
      if (Test-Path -LiteralPath $Dest) { Remove-Item -LiteralPath $Dest -Recurse -Force -ErrorAction Stop }
      Copy-Item -LiteralPath $Source -Destination $Dest -Recurse -Force -ErrorAction Stop
      break
    } catch {
      if ($attempt -eq 5) { throw }
      Start-Sleep -Milliseconds (400 * $attempt)
    }
  }
  Get-ChildItem -LiteralPath $Dest -Recurse -Directory -Filter "__pycache__" -ErrorAction SilentlyContinue |
    Remove-Item -Recurse -Force
  Write-Host "[release] Synced bundled $Label from $Source"
  return $true
}

# 发布包里的内嵌 Python 必须带上电脑操控依赖（截屏用 Pillow，控件树用 uiautomation/comtypes）。
# 这些包体积大且不入库，prepare-python.ps1 会整体复制，但单独跑 build-release 时容易漏；
# 因此构建前从 Core 的 venv 强制同步一次，并在打包前用内嵌解释器实测 import。
function Sync-BundledRuntimeDeps([string]$Dest) {
  $candidates = @()
  if ($env:YOAI_PYTHON_SITE_PACKAGES) { $candidates += $env:YOAI_PYTHON_SITE_PACKAGES }
  if ($env:YAI_CORE_SRC) {
    $candidates += (Join-Path $env:YAI_CORE_SRC ".venv\Lib\site-packages")
    $candidates += (Join-Path (Split-Path -Parent $env:YAI_CORE_SRC) ".venv\Lib\site-packages")
  }
  $candidates += (Join-Path (Split-Path -Parent $repo) "YAI Agent Core\.venv\Lib\site-packages")
  $candidates += (Join-Path $repo ".venv\Lib\site-packages")
  $source = $candidates | Where-Object {
    $_ -and (Test-Path -LiteralPath (Join-Path $_ "PIL")) -and
    (Test-Path -LiteralPath (Join-Path $_ "uiautomation"))
  } | Select-Object -First 1
  if (-not $source) {
    Write-Warning "[release] 未找到 Pillow/uiautomation 依赖源，跳过同步（安装包的电脑操控依赖可能不全）。"
    return
  }
  # 互联模块依赖 cryptography + websockets（Core venv 若未装则先补装进源 venv）
  if (-not (Test-Path (Join-Path $source "cryptography")) -or -not (Test-Path (Join-Path $source "websockets"))) {
    $venvDir = Split-Path -Parent (Split-Path -Parent $source)
    $venvPy = Join-Path $venvDir "Scripts\python.exe"
    if (Test-Path $venvPy) {
      Write-Host "[release] Installing cryptography/websockets into Core venv for interop..."
      & $venvPy -m pip install --quiet cryptography websockets 2>$null
      if ($LASTEXITCODE -ne 0) {
        $uvCmd = Get-Command uv -ErrorAction SilentlyContinue
        $uv = if ($uvCmd) { $uvCmd.Source } elseif (Test-Path (Join-Path $env:USERPROFILE ".local\bin\uv.exe")) { Join-Path $env:USERPROFILE ".local\bin\uv.exe" } else { $null }
        if ($uv) { & $uv pip install --python $venvPy cryptography websockets }
      }
    }
  }
  foreach ($pattern in @(
      "PIL", "pillow-*", "uiautomation", "uiautomation-*", "comtypes", "comtypes-*",
      "cryptography", "cryptography-*", "cffi", "cffi-*", "_cffi_backend*", "pycparser", "pycparser-*",
      "websockets", "websockets-*"
  )) {
    $items = Get-ChildItem -LiteralPath $source -Filter $pattern -ErrorAction SilentlyContinue
    if (-not $items) {
      Write-Warning "[release] 依赖源缺少 $pattern（$source）"
      continue
    }
    foreach ($item in $items) {
      $target = Join-Path $Dest $item.Name
      if (Test-Path -LiteralPath $target) { Remove-Item -LiteralPath $target -Recurse -Force }
      Copy-Item -LiteralPath $item.FullName -Destination $target -Recurse -Force
    }
  }
  Write-Host "[release] Synced bundled runtime deps (Pillow/uiautomation/comtypes) from $source"
}

if (-not $NoBuild) {
  $sitePackages = Join-Path $appDir "src-tauri\resources\python\Lib\site-packages"
  $yoaiSource = Join-Path $repo "src\yoai"
  if (-not (Test-Path -LiteralPath (Join-Path $yoaiSource "__init__.py"))) {
    throw "Repo yoai package not found: $yoaiSource"
  }
  $null = Sync-BundledPackage $yoaiSource (Join-Path $sitePackages "yoai") "yoai"
  $coreSrc = $env:YAI_CORE_SRC
  $yaiCoreSource = $null
  if ($coreSrc -and (Test-Path -LiteralPath (Join-Path $coreSrc "yai_core\__init__.py"))) {
    $yaiCoreSource = Join-Path $coreSrc "yai_core"
  } elseif ($coreSrc -and (Test-Path -LiteralPath (Join-Path $coreSrc "src\yai_core\__init__.py"))) {
    $yaiCoreSource = Join-Path $coreSrc "src\yai_core"
  } else {
    $siblingCore = Join-Path (Split-Path -Parent $repo) "YAI Agent Core\src\yai_core"
    if (Test-Path -LiteralPath (Join-Path $siblingCore "__init__.py")) { $yaiCoreSource = $siblingCore }
  }
  if ($yaiCoreSource) {
    $null = Sync-BundledPackage $yaiCoreSource (Join-Path $sitePackages "yai_core") "yai_core"
  }
  # Core 版本锁硬门禁：打包前清理旧 dist-info 并用内嵌 Python 实测 import 与版本一致
  $lockFile = Join-Path $repo "core.lock.json"
  if (-not (Test-Path -LiteralPath $lockFile)) { throw "core.lock.json missing" }
  $lockVer = [string]((Get-Content $lockFile -Raw | ConvertFrom-Json).version)
  Get-ChildItem -LiteralPath $sitePackages -Directory -Filter "yai_agent_core-*.dist-info" -ErrorAction SilentlyContinue |
    Where-Object { $_.Name -ne "yai_agent_core-$lockVer.dist-info" } |
    Remove-Item -Recurse -Force -ErrorAction SilentlyContinue
  # 本地源码同步 Core 时补齐对应版本的 dist-info/METADATA，保证 importlib.metadata.version 与源码版本一致
  $coreDistInfo = Join-Path $sitePackages "yai_agent_core-$lockVer.dist-info"
  if (-not (Test-Path -LiteralPath (Join-Path $coreDistInfo "METADATA"))) {
    New-Item -ItemType Directory -Path $coreDistInfo -Force | Out-Null
    Set-Content -LiteralPath (Join-Path $coreDistInfo "METADATA") -Encoding ASCII -Value "Metadata-Version: 2.1`nName: yai-agent-core`nVersion: $lockVer`n"
  }
  Sync-BundledRuntimeDeps $sitePackages
  & (Join-Path $PSScriptRoot "ensure-office-deps.ps1") -SitePackages $sitePackages
  $bundledPython = Join-Path $appDir "src-tauri\resources\python\python.exe"
  if (-not (Test-Path -LiteralPath $bundledPython)) {
    throw "Bundled Python is missing: $bundledPython"
  }
  $oldPythonPath = $env:PYTHONPATH
  $env:PYTHONPATH = ""
  try {
    & $bundledPython -c "import os, sys; sp = os.path.normcase(os.path.join(os.path.dirname(sys.executable), 'Lib', 'site-packages')); assert os.path.normcase(yai_core.__file__).startswith(sp) and os.path.normcase(yoai.__file__).startswith(sp)" 2>$null
    & $bundledPython -c "import os, sys; sp = os.path.normcase(os.path.join(os.path.dirname(sys.executable), 'Lib', 'site-packages')); import PIL, PIL.ImageGrab, uiautomation, comtypes, cryptography, websockets, pypdf, openpyxl"
    if ($LASTEXITCODE -ne 0) {
      throw "Bundled Python dependency check failed (Pillow/uiautomation/comtypes/cryptography/websockets/pypdf/openpyxl)"
    }
    & $bundledPython -c "import os, sys, importlib.metadata as md; sp = os.path.normcase(os.path.join(os.path.dirname(sys.executable), 'Lib', 'site-packages')); import yai_core, yoai; assert os.path.normcase(yai_core.__file__).startswith(sp), yai_core.__file__; assert os.path.normcase(yoai.__file__).startswith(sp), yoai.__file__; ver = md.version('yai-agent-core'); assert ver == '$lockVer', f'core version mismatch: {ver} != $lockVer'; import yoai.tools_workbench, yoai.workbench_store, yoai.workbench_traffic, yoai.workbench_notes_helper, yoai.tools_canvas, yoai.canvas_engine, yoai.canvas_export, yoai.canvas_chain, yoai.canvas_3d; print('[release] Core', ver, yai_core.__file__)"
    if ($LASTEXITCODE -ne 0) { throw "Bundled Core/yoai import or version-lock check failed" }
    & $bundledPython -c "from yoai.interop.crypto import generate_pair_secret, generate_nonce_b64, derive_session_key, encrypt_envelope, decrypt_envelope; s=generate_pair_secret(); n=generate_nonce_b64(); k=derive_session_key(s,n,n); e=encrypt_envelope(k,'0123456789abcdef',{'type':'chat','text':'ok'}); assert decrypt_envelope(k,'0123456789abcdef',e)['text']=='ok'"
    if ($LASTEXITCODE -ne 0) { throw "Bundled Python interop crypto self-check failed" }
  } finally {
    $env:PYTHONPATH = $oldPythonPath
  }
  Write-Host "[release] Verified bundled Python computer-control deps (Pillow/uiautomation/comtypes)"

  if (-not $env:TAURI_SIGNING_PRIVATE_KEY) {
    $defaultUpdaterKey = Join-Path $env:USERPROFILE ".yoai\updater.key"
    if (Test-Path $defaultUpdaterKey) {
      # 必须传私钥文件文本内容而非文件路径：Tauri 对路径方式会走交互式密码提示，
      # 无密码 key 在后台/CI 隐藏窗口下会卡死在「expect a prompt for password」；
      # 传文本内容则无密码 key 直接按空密码签名完成（不弹提示），有密码 key 走下面的 PASSWORD。
      $env:TAURI_SIGNING_PRIVATE_KEY = (Get-Content -LiteralPath $defaultUpdaterKey -Raw).Trim()
    }
  }
  if (-not $env:TAURI_SIGNING_PRIVATE_KEY_PASSWORD -and $env:TAURI_SIGNING_PRIVATE_KEY_PASSWORD_FILE) {
    if (Test-Path -LiteralPath $env:TAURI_SIGNING_PRIVATE_KEY_PASSWORD_FILE) {
      $pw = (Get-Content -LiteralPath $env:TAURI_SIGNING_PRIVATE_KEY_PASSWORD_FILE -Raw).Trim()
      [System.Environment]::SetEnvironmentVariable('TAURI_SIGNING_PRIVATE_KEY_PASSWORD', $pw, 'Process')
    }
  }
  # updater.key 是「空密码」加密的 rsign 私钥。必须确保环境变量存在且为 ""（空字符串）：
  # 变量缺失时 Tauri 会交互读取 stdin 提示密码，stdin 被 npm 管道挂住时后台构建永久卡死；
  # 显式传空字符串则 Tauri 直接用它解密、不读 stdin。用 .NET API 避免 PS 下 $env:X="" 被当成删除变量。
  if ($null -eq [System.Environment]::GetEnvironmentVariable('TAURI_SIGNING_PRIVATE_KEY_PASSWORD')) {
    [System.Environment]::SetEnvironmentVariable('TAURI_SIGNING_PRIVATE_KEY_PASSWORD', '', 'Process')
  }
  $extraToolDirs = @("C:\Program Files\nodejs", "$env:USERPROFILE\.cargo\bin") | Where-Object { Test-Path $_ }
  & (Join-Path $PSScriptRoot "build-env.ps1")
  foreach ($d in $extraToolDirs) {
    if ($env:PATH -notlike "*$d*") { $env:PATH = "$d;$env:PATH" }
  }
  $npmCmd = "C:\Program Files\nodejs\npm.cmd"
  if (-not (Test-Path $npmCmd)) { $npmCmd = (Get-Command npm.cmd -ErrorAction SilentlyContinue).Source }
  if (-not $npmCmd) { throw "npm.cmd not found on PATH after build-env" }
  Push-Location $appDir
  try {
    & $npmCmd run tauri build
    if ($LASTEXITCODE -ne 0) { throw "tauri build failed ($LASTEXITCODE)" }
  } finally { Pop-Location }
}

$bundle = Join-Path $appDir "src-tauri\target\release\bundle"
$conf = Get-Content (Join-Path $appDir "src-tauri\tauri.conf.json") -Raw | ConvertFrom-Json
$version = [string]$conf.version
$targets = @(
  (Join-Path $appDir "src-tauri\target\release\yoai-desktop-tauri.exe"),
  (Join-Path $bundle "nsis\YoAi_${version}_x64-setup.exe"),
  (Join-Path $bundle "msi\YoAi_${version}_x64_en-US.msi")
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