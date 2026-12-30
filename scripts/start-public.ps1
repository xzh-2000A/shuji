#Requires -Version 7.0
<#
.SYNOPSIS
  启动完整本地《枢机》运行栈（可选进阶）。缺依赖时逐项列出，不假装启动成功。
.DESCRIPTION
  先运行 quickstart.ps1（或用 -SkipQuickstart 跳过），再核对 vendor / .local 必需可执行文件；
  全部存在后调用 scripts/runtime.py start 并显示状态。
  真实材料/数据库/Ollama 需按 docs/INSTALL.md 自行准备。
#>
[CmdletBinding()]
param(
  [switch]$SkipQuickstart,
  [switch]$FetchDeps
)
$ErrorActionPreference = 'Stop'
$root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
Set-Location -LiteralPath $root
function Say([string]$m, [string]$c = 'Gray') { Write-Host $m -ForegroundColor $c }

if (-not $SkipQuickstart) {
  & pwsh -NoProfile -File (Join-Path $PSScriptRoot 'quickstart.ps1') -SkipTests
  if ($LASTEXITCODE -ne 0) { Write-Host 'quickstart.ps1 未通过，停止。' -ForegroundColor Red; exit 1 }
}

$py = Join-Path $root '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $py)) { Say '缺少 .venv，请先运行 scripts\quickstart.ps1' 'Red'; exit 1 }

$required = @(
  @{ Name='PostgreSQL 16.16 + TimescaleDB + pgvector'; Path='.local\g1\core-runtime\pg16\bin\postgres.exe'; Auto=$false; Hint='手动准备自定义运行时：见 docs/INSTALL.md §4' },
  @{ Name='Temurin JDK 21'; Path='services\projections\vendor\kafka-debezium\tools\jdk\bin\java.exe'; Alt='services\projections\vendor\kafka-debezium\tools\jdk\jdk-21.0.13.1+2\bin\java.exe'; Auto=$true; Hint='pwsh -File scripts\fetch-deps.ps1 -Only temurin-jdk' },
  @{ Name='Apache Kafka 4.4.0'; Path='services\projections\vendor\kafka-debezium\tools\kafka\kafka_2.13-4.4.0\bin\windows\kafka-server-start.bat'; Auto=$true; Hint='pwsh -File scripts\fetch-deps.ps1 -Only kafka' },
  @{ Name='Debezium PostgreSQL 连接器'; Path='services\projections\vendor\kafka-debezium\tools\debezium\debezium-connector-postgres\debezium-connector-postgres-3.8.0.Final.jar'; Auto=$true; Hint='pwsh -File scripts\fetch-deps.ps1 -Only debezium-plugin,debezium-jdbc' },
  @{ Name='Temporal dev server'; Path='workflows\temporal\vendor\devserver\temporal-sdk-python-1.38.0.exe'; Auto=$true; Hint='pwsh -File scripts\fetch-deps.ps1 -Only temporal' },
  @{ Name='SeaweedFS 4.59'; Path='infra\backup\vendor\seaweedfs-4.59-win-amd64\weed.exe'; Auto=$true; Hint='pwsh -File scripts\fetch-deps.ps1 -Only seaweedfs' },
  @{ Name='OpenFGA 1.23.1'; Path='integrations\policy_opena\vendor\openfga\openfga_1.23.1_windows_amd64.tar.gz'; Auto=$true; Hint='pwsh -File scripts\fetch-deps.ps1 -Only openfga' },
  @{ Name='OPA 1.23.3'; Path='integrations\policy_opena\vendor\opa\opa_windows_amd64.exe'; Auto=$true; Hint='pwsh -File scripts\fetch-deps.ps1 -Only opa' },
  @{ Name='Ollama'; Path='.local\g2\ollama\install\ollama.exe'; Auto=$false; Hint='手动从 https://ollama.com/download 安装并按 docs/INSTALL.md §4 放置' }
)
function Get-Missing {
  $miss = @()
  foreach ($r in $required) {
    $ok = Test-Path -LiteralPath (Join-Path $root $r.Path)
    if (-not $ok -and $r.Alt) { $ok = Test-Path -LiteralPath (Join-Path $root $r.Alt) }
    if (-not $ok) { $miss += $r }
  }
  return $miss
}
$missing = Get-Missing
if ($missing.Count -gt 0 -and $FetchDeps) {
  Say '缺少部分依赖，先尝试自动下载可自动获取的项...' 'Yellow'
  $names = $missing | Where-Object { $_.Auto } | ForEach-Object {
    switch -Wildcard ($_.Name) {
      'Temurin*' { 'temurin-jdk' } 'Apache*' { 'kafka' } 'Debezium*' { 'debezium-plugin','debezium-jdbc' } 'Temporal*' { 'temporal' } 'SeaweedFS*' { 'seaweedfs' } 'OpenFGA*' { 'openfga' } 'OPA*' { 'opa' } default { $null }
    }
  } | Where-Object { $_ }
  if ($names.Count -gt 0) { & pwsh -NoProfile -File (Join-Path $PSScriptRoot 'fetch-deps.ps1') -Only $names }
  $missing = Get-Missing
}
if ($missing.Count -gt 0) {
  Say "`n还不能启动完整本地运行栈：缺少 $($missing.Count) 项依赖。" 'Yellow'
  foreach ($m in $missing) {
    Say ("  - {0}`n      路径: {1}`n      处理: {2}" -f $m.Name, $m.Path, $m.Hint) 'Yellow'
  }
  Say "`n先看 docs/INSTALL.md；可先运行 scripts/quickstart.ps1 用零密钥核心体验。" 'Yellow'
  exit 2
}

Say '依赖齐全，启动 scripts\runtime.py start ...' 'Cyan'
& $py (Join-Path $root 'scripts\runtime.py') start
if ($LASTEXITCODE -ne 0) { Say "runtime.py start 退出码 $LASTEXITCODE；请查看 .local\runtime\logs。" 'Red'; exit 1 }
& $py (Join-Path $root 'scripts\runtime.py') status
exit $LASTEXITCODE
