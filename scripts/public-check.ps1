#Requires -Version 7.0
<#
.SYNOPSIS
  公开快速开始检查器：只读核对已安装状态，缺项明确标 FAIL/WARN，不装依赖、不伪造通过。
#>
[CmdletBinding()]
param([switch]$SkipWeb)
$ErrorActionPreference = 'Stop'
$root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
Set-Location -LiteralPath $root
$script:failed = 0
function Check([string]$name, [bool]$ok, [string]$detail, [bool]$warnOnly = $false) {
  if ($ok) { $tag = 'PASS'; $color = 'Green' }
  elseif ($warnOnly) { $tag = 'WARN'; $color = 'Yellow' }
  else { $tag = 'FAIL'; $color = 'Red'; $script:failed++ }
  Write-Host ("[{0}] {1}: {2}" -f $tag, $name, $detail) -ForegroundColor $color
}

$py = Join-Path $root '.venv\Scripts\python.exe'
$huiji = Join-Path $root '.venv\Scripts\huiji.exe'
Check 'Python 虚拟环境' (Test-Path -LiteralPath $py) $py
if (Test-Path -LiteralPath $py) {
  $pv = (& $py --version 2>&1 | Out-String).Trim()
  $okPy = $pv -match 'Python 3\.(1[2-9]|[2-9][0-9])'
  Check 'Python 版本（>=3.12）' $okPy $pv
} else { Check 'CLI 可执行文件' $false $huiji }

if (Test-Path -LiteralPath $huiji) {
  $ver = (& $huiji --version 2>&1 | Out-String).Trim()
  $code = $LASTEXITCODE
  Check 'huiji --version' ($code -eq 0 -and $ver.Length -gt 0) "exit=$code $ver"
  $docOut = (& $huiji doctor 2>&1 | Out-String).Trim()
  $docCode = $LASTEXITCODE
  Check 'huiji doctor' ($docCode -eq 0) "exit=$docCode"
  if ($docOut.Length -gt 0) {
    $flat = ($docOut -replace '\s+', ' ')
    if ($flat.Length -gt 700) { $flat = $flat.Substring(0, 700) + ' ...（完整输出请直接运行 huiji doctor）' }
    Write-Host "      $flat" -ForegroundColor DarkGray
  }
} else { Check 'huiji --version / doctor' $false '缺少 .venv\Scripts\huiji.exe，请先运行 scripts\quickstart.ps1' }

if (-not $SkipWeb) {
  $build = Join-Path $root 'apps\web\.next\BUILD_ID'
  Check 'Web 生产构建' (Test-Path -LiteralPath $build) $(if (Test-Path -LiteralPath $build) { $build } else { '缺少 .next\BUILD_ID（运行 quickstart.ps1 或 npm run build）' })
  $lock = Join-Path $root 'apps\web\package-lock.json'
  Check '前端锁文件 package-lock.json' (Test-Path -LiteralPath $lock) $lock
}

$envFile = Join-Path $root '.env'
Check '模型配置文件 .env（可选）' (Test-Path -LiteralPath $envFile) $(if (Test-Path -LiteralPath $envFile) { '存在（内容不打印）' } else { '未创建；照 .env.example 复制即可，不配也能跑 doctor/前端' }) $true
Check 'LiteLLM 本地轮子（发行包自带）' (Test-Path -LiteralPath (Join-Path $root 'integrations\model_litellm\vendor\litellm-1.115.0-cp310-abi3-win_amd64.whl')) 'integrations\model_litellm\vendor\litellm-1.115.0-cp310-abi3-win_amd64.whl' $true

$runtimeCfg = Join-Path $root '.local\runtime\runtime.json'
Check '完整本地运行栈（可选）' (Test-Path -LiteralPath $runtimeCfg) $(if (Test-Path -LiteralPath $runtimeCfg) { '已有 .local/runtime/runtime.json；可用 python scripts\runtime.py status 查看' } else { '未配置；公开早期体验只需核心检查，完整栈见 docs/INSTALL.md §5' }) $true

Write-Host ''
if ($script:failed -gt 0) { Write-Host "公开检查未通过：$($script:failed) 项 FAIL。" -ForegroundColor Red; exit 1 }
Write-Host '公开检查通过（0 项 FAIL）。' -ForegroundColor Green
exit 0
