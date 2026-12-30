#Requires -Version 7.0
<#
.SYNOPSIS
  《枢机》架构快速开始（零密钥核心）：Python 依赖 + CLI + Next.js 前端 + 离线检查。
.DESCRIPTION
  幂等，可重复运行；不读取/需要 .local、真实记忆材料或任何 API Key。
  完整本地运行栈属进阶可选：见 docs/INSTALL.md 与 scripts/fetch-deps.ps1。
#>
[CmdletBinding()]
param(
  [switch]$SkipWeb,
  [switch]$SkipTests
)
$ErrorActionPreference = 'Stop'
$root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
Set-Location -LiteralPath $root
function Step([string]$m) { Write-Host "`n==> $m" -ForegroundColor Cyan }
function Fail([string]$m) { Write-Host "`nERROR: $m" -ForegroundColor Red; exit 1 }
function Need-Tool([string]$name) {
  $c = Get-Command $name -ErrorAction SilentlyContinue
  if (-not $c) { return $null }
  return $c
}

Step '1/5 检查 Python uv 与项目虚拟环境'
$uv = Need-Tool 'uv'
if (-not $uv) { Fail '未找到 uv。请先安装：https://docs.astral.sh/uv/getting-started/installation/ ，然后重开终端再运行。' }
$py = Join-Path $root '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $py)) {
  Write-Host '创建 .venv（Python 3.12）...'
  & $uv.Source venv .venv --python 3.12
  if ($LASTEXITCODE -ne 0) { Fail 'uv venv 创建失败。请确认已安装 Python 3.12 或允许 uv 下载它。' }
}
Step '2/5 安装锁定依赖（uv sync --frozen --extra dev）'
& $uv.Source sync --frozen --extra dev
if ($LASTEXITCODE -ne 0) {
  Fail 'uv sync 失败。若报 litellm 本地轮子缺失：请使用公开发行包（内含 integrations/model_litellm/vendor），或按 docs/INSTALL.md 准备该轮子。'
}
$huiji = Join-Path $root '.venv\Scripts\huiji.exe'
if (-not (Test-Path -LiteralPath $huiji)) { Fail '安装后找不到 .venv\Scripts\huiji.exe' }

if (-not $SkipWeb) {
  Step '3/5 构建 Web 前端（Next.js 生产构建）'
  $node = Need-Tool 'node'
  $npm = Need-Tool 'npm'
  if (-not $node -or -not $npm) { Fail '未找到 Node.js / npm。安装 Node.js 22+（https://nodejs.org/）后重试，或加 -SkipWeb 只跑后端。' }
  $major = [int](((& $node.Source --version) -replace '^v','').Split('.')[0])
  if ($major -lt 22) { Fail "Node.js 版本过低（当前 $(& $node.Source --version)），需要 22 或更高。" }
  Push-Location -LiteralPath (Join-Path $root 'apps\web')
  try {
    if (Test-Path -LiteralPath 'package-lock.json') {
      Write-Host 'npm ci ...'
      & $npm.Source ci --no-audit --no-fund
    } else {
      Write-Host 'npm install ...（未找到 package-lock.json）'
      & $npm.Source install --no-audit --no-fund
    }
    if ($LASTEXITCODE -ne 0) { throw 'npm 安装依赖失败' }
    Write-Host 'npm run build ...'
    & $npm.Source run build
    if ($LASTEXITCODE -ne 0) { throw 'npm run build 失败' }
  } catch {
    Pop-Location
    Fail $_.Exception.Message
  }
  Pop-Location
} else {
  Step '3/5 已跳过 Web 前端构建（-SkipWeb）'
}

if (-not $SkipTests) {
  Step '4/5 运行公开离线测试（不依赖真实证据/密钥）'
  New-Item -ItemType Directory -Path (Join-Path $root '.local\tmp-pytest-public') -Force | Out-Null
  & $py -m pytest tests/test_tools.py tests/test_observations.py -q -p no:cacheprovider --basetemp=.local\tmp-pytest-public --tb=short
  if ($LASTEXITCODE -ne 0) { Fail '公开离线测试未通过，请查看上面的 pytest 输出。' }
} else {
  Step '4/5 已跳过测试（-SkipTests）'
}

Step '5/5 公开检查'
$pc = Join-Path $PSScriptRoot 'public-check.ps1'
if ($SkipWeb) { & pwsh -NoProfile -File $pc -SkipWeb } else { & pwsh -NoProfile -File $pc }
if ($LASTEXITCODE -ne 0) { Fail 'public-check.ps1 未通过，请查看上面的逐项结果。' }

Write-Host "`n快速开始核心检查通过。" -ForegroundColor Green
Write-Host '接下来：' -ForegroundColor Green
Write-Host '  - 复制 .env.example 为 .env 配置模型端点（可选；不配也能跑 doctor 与前端）'
Write-Host '  - 要跑完整本地栈：先看 docs/INSTALL.md §5 与 docs/INSTALL.md'
Write-Host '  - 只复查不重装：pwsh -NoProfile -File .\scripts\public-check.ps1'
exit 0
