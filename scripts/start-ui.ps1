#Requires -Version 7.0
<#
.SYNOPSIS
  一条命令启动枢机架构台（本地可运行新 UI）。
.DESCRIPTION
  只需 Python 3.12（可用 uv 自动定位）。无需数据库、模型密钥或外部服务；
  数据只写入本机 .local/public-console/。按 Ctrl+C 停止。
#>
[CmdletBinding()]
param(
  [int]$Port = 8788,
  [switch]$NoBrowser
)
$ErrorActionPreference = 'Stop'
$root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$py = Join-Path $root '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $py)) {
  $uv = Get-Command uv -ErrorAction SilentlyContinue
  if ($uv) {
    Write-Host '未找到 .venv，用 uv 定位 Python 3.12 ...'
    $found = & $uv.Source python find 3.12 2>$null
    if ($LASTEXITCODE -ne 0 -or -not $found) {
      Write-Host '本机还没有 Python 3.12，让 uv 下载一份（只此一次）...'
      & $uv.Source python install 3.12 2>$null | Out-Null
      if ($LASTEXITCODE -eq 0) { $found = & $uv.Source python find 3.12 2>$null }
    }
    if ($LASTEXITCODE -eq 0 -and $found) { $py = ($found | Select-Object -Last 1).Trim() }
  }
}
if (-not (Test-Path -LiteralPath $py)) {
  $p = Get-Command python -ErrorAction SilentlyContinue
  if ($p) { $py = $p.Source }
}
if (-not (Test-Path -LiteralPath $py)) {
  Write-Host '未找到 Python 3.12。请先安装 uv（https://docs.astral.sh/uv/），或运行 scripts\quickstart.ps1 创建 .venv。' -ForegroundColor Red
  exit 1
}
$env:HUIJI_PUBLIC_UI_PORT = "$Port"
$env:HUIJI_NO_BROWSER = if ($NoBrowser) { '1' } else { '0' }
Set-Location -LiteralPath $root
Write-Host "启动枢机架构台：http://127.0.0.1:$Port/" -ForegroundColor Cyan
& $py (Join-Path $root 'apps\public-console\server.py')
exit $LASTEXITCODE
