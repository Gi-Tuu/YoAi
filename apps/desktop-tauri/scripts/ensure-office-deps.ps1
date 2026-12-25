param(
  [Parameter(Mandatory = $true)][string]$SitePackages
)
# 确保打包内嵌 Python 自带 Office/PDF 处理所需的纯 Python 依赖（pypdf/openpyxl/et_xmlfile）。
# 全部为纯 Python 包（无 C 扩展 ABI 绑定），本地已有则零网络跳过；缺失时用系统 Python pip
# 下载 wheel 并解压拷贝到 SitePackages，内嵌 Python 无需自带 pip。
$ErrorActionPreference = "Stop"
$need = @("pypdf", "openpyxl", "et_xmlfile")
$missing = @($need | Where-Object { -not (Test-Path -LiteralPath (Join-Path $SitePackages $_)) })
if ($missing.Count -eq 0) {
  Write-Host "[office-deps] pypdf/openpyxl/et_xmlfile 已在 site-packages，跳过"
  exit 0
}

$sysPy = $null
foreach ($cand in @(
  "C:\Users\$env:USERNAME\AppData\Local\Programs\Python\Python314\python.exe",
  (Get-Command python.exe -ErrorAction SilentlyContinue).Source
)) {
  if ($cand -and (Test-Path -LiteralPath $cand)) { $sysPy = $cand; break }
}
if (-not $sysPy) { throw "未找到系统 Python，无法补齐 Office/PDF 纯 Python 依赖" }

$tmp = Join-Path $env:TEMP ("yoai-office-wheels-" + [Guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory -Path $tmp -Force | Out-Null
try {
  & $sysPy -m pip download --no-deps -d $tmp pypdf openpyxl et_xmlfile --quiet
  if ($LASTEXITCODE -ne 0) { throw "pip download pypdf/openpyxl/et_xmlfile 失败 ($LASTEXITCODE)" }
  New-Item -ItemType Directory -Path $SitePackages -Force | Out-Null
  foreach ($whl in Get-ChildItem -LiteralPath $tmp -Filter "*.whl") {
    $zip = Join-Path $tmp ($whl.BaseName + ".zip")
    $extDir = Join-Path $tmp ($whl.BaseName + "_x")
    Copy-Item -LiteralPath $whl.FullName -Destination $zip -Force
    Expand-Archive -LiteralPath $zip -DestinationPath $extDir -Force
    Get-ChildItem -LiteralPath $extDir -Force | Where-Object { $_.Name -notlike "*.data" } | ForEach-Object {
      $dst = Join-Path $SitePackages $_.Name
      if (Test-Path -LiteralPath $dst) { Remove-Item -LiteralPath $dst -Recurse -Force }
      Copy-Item -LiteralPath $_.FullName -Destination $dst -Recurse -Force
    }
  }
  foreach ($m in $need) {
    if (-not (Test-Path -LiteralPath (Join-Path $SitePackages $m))) { throw "依赖补齐后仍缺失 $m" }
  }
  Write-Host "[office-deps] 已补齐纯 Python Office/PDF 依赖到 $SitePackages"
} finally {
  if (Test-Path -LiteralPath $tmp) { Remove-Item -LiteralPath $tmp -Recurse -Force -ErrorAction SilentlyContinue }
}
