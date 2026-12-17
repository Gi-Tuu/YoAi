# 准备内嵌 Python 运行资源（正式安装包用）。
# 用法：
#   .\scripts\prepare-python.ps1
#   .\scripts\prepare-python.ps1 -PythonHome <可移植 CPython 目录> -CoreRoot <YAI Agent Core 根目录>
param(
  [string]$PythonHome = "",
  [string]$CoreRoot = "",
  [string]$SitePackages = ""
)

$ErrorActionPreference = "Stop"
$appRoot = Split-Path -Parent $PSScriptRoot
$repoRoot = Split-Path -Parent (Split-Path -Parent $appRoot)
$dest = Join-Path $appRoot "src-tauri\resources\python"

if (-not $PythonHome) {
  $uv = Get-Command uv -ErrorAction SilentlyContinue
  if ($uv) {
    $found = (& uv python find 3.13 2>$null | Select-Object -First 1)
    if ($found -and (Test-Path $found)) { $PythonHome = Split-Path -Parent $found }
  }
}
if (-not $PythonHome -or -not (Test-Path (Join-Path $PythonHome "python.exe"))) {
  throw "找不到可移植 Python 3.13。请安装 uv 或传 -PythonHome 指向 python-build-standalone 目录。"
}
if (-not $CoreRoot) {
  $CoreRoot = $env:YAI_CORE_SRC
  if (-not $CoreRoot) {
    $sibling = Join-Path (Split-Path -Parent $repoRoot) "YAI Agent Core"
    if (Test-Path $sibling) { $CoreRoot = $sibling }
  }
}
if (-not $CoreRoot -or -not (Test-Path (Join-Path $CoreRoot "src\yai_core"))) {
  throw "找不到 YAI Agent Core 源码。请设置 YAI_CORE_SRC 或传 -CoreRoot。"
}
if (-not $SitePackages) { $SitePackages = Join-Path $CoreRoot ".venv\Lib\site-packages" }
if (-not (Test-Path $SitePackages)) {
  throw "找不到依赖目录：$SitePackages（需要含 anthropic / httpx2 / pydantic 等运行依赖）"
}

Write-Host "[python] 源解释器：$PythonHome"
Write-Host "[python] Core 源码：$CoreRoot"
Write-Host "[python] 依赖来源：$SitePackages"

if (Test-Path $dest) {
  Get-ChildItem -LiteralPath $dest -Force | Where-Object { $_.Name -notin @("README.txt", ".gitignore") } |
    Remove-Item -Recurse -Force
} else {
  New-Item -ItemType Directory -Path $dest | Out-Null
}

# 1) 可移植 CPython：跳过头文件、tcl、include、libs、Scripts 等桌面端用不到的部分。
foreach ($name in @("python.exe", "pythonw.exe", "python3.dll", "python313.dll",
                     "vcruntime140.dll", "vcruntime140_1.dll", "LICENSE.txt")) {
  $p = Join-Path $PythonHome $name
  if (Test-Path $p) { Copy-Item $p (Join-Path $dest $name) }
}
foreach ($dir in @("DLLs", "Lib")) {
  $src = Join-Path $PythonHome $dir
  if (-not (Test-Path $src)) { continue }
  $dst = Join-Path $dest $dir
  New-Item -ItemType Directory -Path $dst -Force | Out-Null
  Get-ChildItem -LiteralPath $src -Force | Where-Object {
    $_.Name -notin @("site-packages", "test", "__pycache__")
  } | ForEach-Object {
    Copy-Item $_.FullName (Join-Path $dst $_.Name) -Recurse -Force
  }
}

# 2) 第三方运行依赖：排除开发/测试/GUI 重型包，只保留桌面 runtime 需要的。
$spDest = Join-Path $dest "Lib\site-packages"
New-Item -ItemType Directory -Path $spDest -Force | Out-Null
$exclude = @(
  "PySide6", "shiboken6", "pyside6*", "PyInstaller", "pyinstaller*", "altgraph*",
  "pefile*", "peutils.py", "_pyinstaller*", "pytest*", "_pytest", "pluggy*",
  "iniconfig*", "setuptools*", "_distutils_hack*", "distutils-precedence.pth",
  "_virtualenv*", "__pycache__", "*.pth"
)
Get-ChildItem -LiteralPath $SitePackages -Force | Where-Object {
  $name = $_.Name
  $skip = $false
  foreach ($pat in $exclude) { if ($name -like $pat) { $skip = $true; break } }
  -not $skip
} | ForEach-Object {
  Copy-Item $_.FullName (Join-Path $spDest $_.Name) -Recurse -Force
}

# 3) YoAi 与 YAI Agent Core 源码直接落在 site-packages，脱离仓库也能 import。
Copy-Item (Join-Path $repoRoot "src\yoai") (Join-Path $spDest "yoai") -Recurse -Force
Copy-Item (Join-Path $CoreRoot "src\yai_core") (Join-Path $spDest "yai_core") -Recurse -Force
Get-ChildItem $spDest -Recurse -Directory -Filter "__pycache__" -ErrorAction SilentlyContinue |
  Remove-Item -Recurse -Force

Test-Path (Join-Path $dest "python.exe") | Out-Null
$size = (Get-ChildItem $dest -Recurse -File | Measure-Object Length -Sum).Sum / 1MB
Write-Host ("[python] 完成：{0}（{1:N1} MB）" -f $dest, $size)