# Tauri 构建环境准备（Windows PowerShell）
# 作用：把 MSVC 的 link.exe 放到 PATH 最前，压过 Git Bash 的 GNU link.exe，
#       并注入 VC 的 include/lib 环境变量（优先 DevShell，回退 vcvars64）。
#
# 用法（在 PowerShell 里）：
#   .\scripts\build-env.ps1        # 只设置当前会话环境
#   .\scripts\build-env.ps1 -Build # 设置环境并直接构建
#
# 编码要求：本文件含中文注释，必须存成 UTF-8 with BOM。
# Windows PowerShell 5.1 会把无 BOM 的 UTF-8 当 ANSI 解析，注释里的中文会变成乱码并连带解析错位。

param([switch]$Build)

$ErrorActionPreference = "Stop"

# 1. 找 vswhere
$vswhere = "${env:ProgramFiles(x86)}\Microsoft Visual Studio\Installer\vswhere.exe"
if (-not (Test-Path $vswhere)) { throw "vswhere not found - install VS Build Tools first" }

# 2. 找最新 VS 安装（含 VC 工具集）
$vsPath = & $vswhere -latest -products * -property installationPath | Select-Object -First 1
if (-not $vsPath) {
  # vswhere 还没注册（安装器仍在收尾）：直接探测常见 BuildTools 路径
  foreach ($candidate in @(
      "${env:ProgramFiles(x86)}\Microsoft Visual Studio\2022\BuildTools",
      "$env:ProgramFiles\Microsoft Visual Studio\2022\BuildTools")) {
    if (Test-Path (Join-Path $candidate "VC\Auxiliary\Build\vcvars64.bat")) {
      $vsPath = $candidate; break
    }
  }
}
if (-not $vsPath) { throw "VS install not found - install VS Build Tools first" }

# 3. 注入 VC 环境：优先用 VS 自带的 DevShell 模块（PowerShell 原生，不经过 cmd）；
#    找不到模块时回退到 vcvars64.bat。
#    注意：回退分支必须用 `call "<vcvars64>" && set` 这种单字符串写法——cmd /c 会剥掉最外层
#    引号；早期版本把 `&&` 也用引号包起来，cmd 会把它当成参数，报 `'" set"' is not recognized`。
$devShell = Join-Path $vsPath "Common7\Tools\Microsoft.VisualStudio.DevShell.dll"
if (Test-Path $devShell) {
  Import-Module $devShell
  Enter-VsDevShell -VsInstallPath $vsPath -SkipAutomaticLocation -DevCmdArguments "-arch=x64 -host_arch=x64"
} else {
  $vcvars = Join-Path $vsPath "VC\Auxiliary\Build\vcvars64.bat"
  if (-not (Test-Path $vcvars)) { throw "vcvars64.bat not found: $vcvars" }
  $envLines = cmd /c ('call "' + $vcvars + '" && set')
  foreach ($line in $envLines) {
    if ($line -match "^([^=]+)=(.*)$") {
      $name = $Matches[1]
      $value = $Matches[2]
      if ($name -eq "PATH" -or $name -eq "INCLUDE" -or $name -eq "LIB" -or $name -eq "LIBPATH") {
        [Environment]::SetEnvironmentVariable($name, $value, "Process")
      }
    }
  }
}

# 4. 验证：link.exe 必须是 MSVC 版（不是 Git Bash 的 GNU link）
$linkPath = (Get-Command link.exe -ErrorAction SilentlyContinue).Source
if (-not $linkPath -or $linkPath -notmatch "Visual Studio") {
  throw "link.exe is not MSVC (current: $linkPath). Check PATH vs Git Bash."
}
Write-Host "[build-env] MSVC linker ready: $linkPath"

if ($Build) {
  $root = Split-Path -Parent $PSScriptRoot
  Push-Location $root
  try {
    npm run tauri build -- --no-bundle
    if ($LASTEXITCODE -ne 0) { throw "Tauri build failed (exit $LASTEXITCODE)" }
    Write-Host "[build-env] build success"
  } finally { Pop-Location }
}
