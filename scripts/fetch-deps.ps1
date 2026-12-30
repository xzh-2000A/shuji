#Requires -Version 7.0
<#
.SYNOPSIS
  自动下载“完整本地运行栈”的可自动获取依赖到项目 vendor 目录。
.DESCRIPTION
  只写入本仓库的 services/.../vendor、infra/.../vendor、workflows/.../vendor、integrations/.../vendor。
  不写 .local（PostgreSQL/Ollama 自定义运行时与真实材料需手动准备，见 docs/INSTALL.md）。
  -Check 只检查已有文件并 HEAD 验证官方 URL，不下载。
#>
[CmdletBinding()]
param(
  [switch]$Check,
  [string[]]$Only = @()
)
$ErrorActionPreference = 'Stop'
$root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
function Say([string]$m, [string]$c = 'Gray') { Write-Host $m -ForegroundColor $c }
function Fail([string]$m) { Write-Host "ERROR: $m" -ForegroundColor Red; exit 1 }

$ua = 'huiji-public-fetch/0.6'
$deps = @(
  @{ Name='temurin-jdk'; Label='Temurin JDK 21.0.13.1+2'; Kind='zip-dir'; Url='https://github.com/adoptium/temurin21-binaries/releases/download/jdk-21.0.13.1%2B2/OpenJDK21U-jdk_x64_windows_hotspot_21.0.13.1_2.zip'; Dest='services\projections\vendor\kafka-debezium\tools\jdk'; Find='bin\java.exe' },
  @{ Name='kafka'; Label='Apache Kafka 4.4.0'; Kind='tgz'; Url='https://archive.apache.org/dist/kafka/4.4.0/kafka_2.13-4.4.0.tgz'; Dest='services\projections\vendor\kafka-debezium\tools\kafka'; Check='kafka_2.13-4.4.0\bin\windows\kafka-server-start.bat'; Find='kafka_2.13-4.4.0\bin\windows\kafka-server-start.bat' },
  @{ Name='debezium-plugin'; Label='Debezium 3.8.0.Final PostgreSQL connector'; Kind='debezium'; Url='https://repo1.maven.org/maven2/io/debezium/debezium-connector-postgres/3.8.0.Final/debezium-connector-postgres-3.8.0.Final-plugin.tar.gz'; Dest='services\projections\vendor\kafka-debezium\tools\debezium\debezium-connector-postgres'; Check='debezium-connector-postgres-3.8.0.Final.jar' },
  @{ Name='debezium-jdbc'; Label='PostgreSQL JDBC 42.7.15'; Kind='file'; Url='https://repo1.maven.org/maven2/org/postgresql/postgresql/42.7.15/postgresql-42.7.15.jar'; Dest='services\projections\vendor\kafka-debezium\tools\debezium\debezium-connector-postgres\postgresql-42.7.15.jar' },
  @{ Name='temporal'; Label='Temporal CLI 1.11.0 (dev server, 本地沿用文件名 temporal-sdk-python-1.38.0.exe)'; Kind='temporal'; Url='https://github.com/temporalio/cli/releases/download/v1.11.0/temporal_cli_1.11.0_windows_amd64.zip'; Dest='workflows\temporal\vendor\devserver\temporal-sdk-python-1.38.0.exe' },
  @{ Name='seaweedfs'; Label='SeaweedFS 4.59'; Kind='zip-dir'; Url='https://github.com/seaweedfs/seaweedfs/releases/download/4.59/windows_amd64.zip'; Dest='infra\backup\vendor\seaweedfs-4.59-win-amd64'; Check='weed.exe'; Find='weed.exe' },
  @{ Name='openfga'; Label='OpenFGA 1.23.1'; Kind='file'; Url='https://github.com/openfga/openfga/releases/download/v1.23.1/openfga_1.23.1_windows_amd64.tar.gz'; Dest='integrations\policy_opena\vendor\openfga\openfga_1.23.1_windows_amd64.tar.gz'; Sha256='ade654c40bb75d7ba9b23aec1de9735270c77bb623f3d011187aca55a599bd04' },
  @{ Name='opa'; Label='OPA 1.23.3'; Kind='file'; Url='https://github.com/open-policy-agent/opa/releases/download/v1.23.3/opa_windows_amd64.exe'; Dest='integrations\policy_opena\vendor\opa\opa_windows_amd64.exe'; Sha256='1e437b6baad831479e3a87a269095cfd2886c1e0c2fe50b017137e25beee650e' },
  @{ Name='prometheus'; Label='Prometheus 3.17.0'; Kind='zip-dir'; Url='https://github.com/prometheus/prometheus/releases/download/v3.17.0/prometheus-3.17.0.windows-amd64.zip'; Dest='infra\observability\prometheus\vendor'; Check='prometheus-3.17.0.windows-amd64\prometheus.exe'; Find='prometheus.exe'; RootDir='prometheus-3.17.0.windows-amd64'; Sha256='855e5b8faef5b332da9ee49dd18cb14eaa8e215cdccf0a7e54c3f24cec39f3d9' },
  @{ Name='grafana'; Label='Grafana 13.4.1'; Kind='zip-dir'; Url='https://dl.grafana.com/oss/release/grafana-13.4.1.windows-amd64.zip'; Dest='infra\observability\grafana\vendor'; Check='grafana-13.4.1\bin\grafana.exe'; Find='bin\grafana.exe'; RootDir='grafana-13.4.1'; Sha256='044ba2ec9ec8c8edaafe900b33350ab72fcfa4fc134e7b2f7acd03efa3533854' },
  @{ Name='loki'; Label='Loki 3.7.11'; Kind='zip-file'; Url='https://github.com/grafana/loki/releases/download/v3.7.11/loki-windows-amd64.exe.zip'; Dest='infra\observability\loki\vendor\loki-windows-amd64.exe'; Sha256='25614f6ac51ffc596a699a77a37ebf6a814587565ea23eb2d4c49e3b7a71efbb' },
  @{ Name='tempo'; Label='Tempo 3.1.2'; Kind='tgz-dir'; Url='https://github.com/grafana/tempo/releases/download/v3.1.2/tempo_3.1.2_windows_amd64.tar.gz'; Dest='infra\observability\tempo\vendor'; Check='tempo.exe'; Sha256='97002d9482c2ba71a69ac66c90726a19045fd6e9caa15241dfb3a59970448575' },
  @{ Name='collector'; Label='OTel Collector Contrib 0.167.0'; Kind='tgz-dir'; Url='https://github.com/open-telemetry/opentelemetry-collector-releases/releases/download/v0.167.0/otelcol-contrib_0.167.0_windows_amd64.tar.gz'; Dest='integrations\obs_opentelemetry\vendor\collector'; Check='otelcol-contrib.exe'; Sha256='ef35fd842f49c3627c3b252a4ff59842114753160fd97fdacb877b3dc218dd51a' }
)

function Test-Url([string]$url) {
  $curl = Get-Command curl.exe -ErrorAction SilentlyContinue
  if (-not $curl) { return 'unknown' }
  $code = & $curl.Source -sS -L -I -m 25 -A $ua -o NUL -w '%{http_code}' $url 2>$null
  if ($LASTEXITCODE -ne 0) { return "err:$LASTEXITCODE" }
  return [string]$code
}
function Get-Sha256([string]$path) { (Get-FileHash -Algorithm SHA256 -LiteralPath $path).Hash.ToLowerInvariant() }
function Download([string]$url, [string]$outFile) {
  $curl = (Get-Command curl.exe -ErrorAction Stop).Source
  Say "  downloading $url" 'DarkGray'
  & $curl -sS -L --fail --retry 3 --retry-delay 2 --connect-timeout 25 -A $ua -o $outFile $url
  if ($LASTEXITCODE -ne 0) { throw "download failed ($LASTEXITCODE): $url" }
}
function Extract-Zip([string]$archive, [string]$dest) {
  $tar = Get-Command tar.exe -ErrorAction SilentlyContinue
  if ($tar) { & $tar.Source -xf $archive -C $dest; if ($LASTEXITCODE -ne 0) { throw "tar extract failed: $archive" } }
  else { Expand-Archive -LiteralPath $archive -DestinationPath $dest -Force }
}
function Extract-Tgz([string]$archive, [string]$dest) {
  & tar.exe -xzf $archive -C $dest
  if ($LASTEXITCODE -ne 0) { throw "tar extract failed: $archive" }
}
function Find-One([string]$dir, [string]$leafRel) {
  $direct = Join-Path $dir $leafRel
  if (Test-Path -LiteralPath $direct) { return $direct }
  $leaf = Split-Path $leafRel -Leaf
  $hit = Get-ChildItem -LiteralPath $dir -Recurse -File -Filter $leaf -ErrorAction SilentlyContinue | Select-Object -First 1
  if ($hit) { return $hit.FullName }
  return $null
}

$failed = 0
foreach ($d in $deps) {
  if ($Only.Count -gt 0 -and ($Only -notcontains $d.Name)) { continue }
  $dest = Join-Path $root $d.Dest
  $ok = $false
  if ($d.Kind -eq 'file' -or $d.Kind -eq 'temporal' -or $d.Kind -eq 'zip-file') { $ok = Test-Path -LiteralPath $dest -PathType Leaf }
  elseif ($d.Check) { $ok = Test-Path -LiteralPath (Join-Path $dest $d.Check) }
  else { $ok = Test-Path -LiteralPath $dest }
  if ($Check) {
    $status = if ($ok) { 'present' } else { 'missing' }
    $http = if ($ok) { '-' } else { Test-Url $d.Url }
    Say ("[{0}] {1,-28} {2,-8} http={3}" -f $d.Name, $d.Label, $status, $http) $(if ($ok) { 'Green' } elseif ($http -eq '200') { 'Yellow' } else { 'Red' })
    if (-not $ok -and $http -ne '200') { $script:failed++ }
    continue
  }
  if ($ok) { Say "[skip] $($d.Name) already present: $($d.Dest)" 'Green'; continue }
  Say "[fetch] $($d.Name) — $($d.Label)" 'Cyan'
  $tmpRoot = Join-Path ([IO.Path]::GetTempPath()) ("huiji-fetch-" + $d.Name)
  if (Test-Path -LiteralPath $tmpRoot) { Remove-Item -LiteralPath $tmpRoot -Recurse -Force }
  New-Item -ItemType Directory -Path $tmpRoot -Force | Out-Null
  try {
    $fileName = [IO.Path]::GetFileName(([Uri]$d.Url).AbsolutePath)
    $archive = Join-Path $tmpRoot $fileName
    Download $d.Url $archive
    if ($d.Sha256) {
      $got = Get-Sha256 $archive
      if ($got -ne $d.Sha256) { throw "SHA256 mismatch for $($d.Name): got $got expected $($d.Sha256)" }
      Say "  sha256 ok: $got" 'DarkGreen'
    } else { Say "  sha256 (未硬编码核对，请对照官方发布页): $(Get-Sha256 $archive)" 'DarkGray' }
    switch ($d.Kind) {
      'file' {
        $dir = Split-Path -Parent $dest; New-Item -ItemType Directory -Path $dir -Force | Out-Null
        Copy-Item -LiteralPath $archive -Destination $dest -Force
      }
      'zip-file' {
        $ex = Join-Path $tmpRoot 'ex'; New-Item -ItemType Directory -Path $ex -Force | Out-Null
        Extract-Zip $archive $ex
        $hit = Get-ChildItem -LiteralPath $ex -Recurse -File -Filter ([IO.Path]::GetFileName($dest)) | Select-Object -First 1
        if (-not $hit) { throw "archive did not contain expected file $([IO.Path]::GetFileName($dest))" }
        $dir = Split-Path -Parent $dest; New-Item -ItemType Directory -Path $dir -Force | Out-Null
        Copy-Item -LiteralPath $hit.FullName -Destination $dest -Force
      }
      'temporal' {
        $ex = Join-Path $tmpRoot 'ex'; New-Item -ItemType Directory -Path $ex -Force | Out-Null
        Extract-Zip $archive $ex
        $hit = Get-ChildItem -LiteralPath $ex -Recurse -File -Filter 'temporal.exe' | Select-Object -First 1
        if (-not $hit) { throw 'temporal_cli archive did not contain temporal.exe' }
        $dir = Split-Path -Parent $dest; New-Item -ItemType Directory -Path $dir -Force | Out-Null
        Copy-Item -LiteralPath $hit.FullName -Destination $dest -Force
      }
      'debezium' {
        $ex = Join-Path $tmpRoot 'ex'; New-Item -ItemType Directory -Path $ex -Force | Out-Null
        Extract-Tgz $archive $ex
        $hit = Get-ChildItem -LiteralPath $ex -Recurse -File -Filter 'debezium-connector-postgres-3.8.0.Final.jar' | Select-Object -First 1
        if (-not $hit) { throw 'debezium plugin archive did not contain connector jar' }
        New-Item -ItemType Directory -Path $dest -Force | Out-Null
        Copy-Item -Path (Join-Path $hit.DirectoryName '*') -Destination $dest -Recurse -Force
      }
      { $_ -in 'zip-dir', 'tgz', 'tgz-dir' } {
        $ex = Join-Path $tmpRoot 'ex'; New-Item -ItemType Directory -Path $ex -Force | Out-Null
        if ($d.Kind -eq 'zip-dir') { Extract-Zip $archive $ex } else { Extract-Tgz $archive $ex }
        $newParent = Split-Path -Parent $dest; New-Item -ItemType Directory -Path $newParent -Force | Out-Null
        if ($d.Kind -eq 'tgz') {
          $top = Get-ChildItem -LiteralPath $ex -Directory | Select-Object -First 1
          if (-not $top) { throw 'archive had no top directory' }
          New-Item -ItemType Directory -Path $dest -Force | Out-Null
          Copy-Item -Path (Join-Path $top.FullName '*') -Destination $dest -Recurse -Force
        } elseif ($d.Find) {
          $hit = Find-One $ex $d.Find
          if (-not $hit) { throw "archive did not contain $($d.Find)" }
          if ($d.RootDir) {
            $srcRoot = Join-Path $ex $d.RootDir
            if (-not (Test-Path -LiteralPath $srcRoot)) { throw "archive did not contain root directory $($d.RootDir)" }
            Copy-Item -Path $srcRoot -Destination $dest -Recurse -Force
          } else {
            # dest itself is the final directory (e.g. jdk -> dest\bin\java.exe; seaweedfs -> dest\weed.exe)
            New-Item -ItemType Directory -Path $dest -Force | Out-Null
            $top = @(Get-ChildItem -LiteralPath $ex -Force)
            if ($top.Count -eq 1 -and $top[0].PSIsContainer) {
              Copy-Item -Path (Join-Path $top[0].FullName '*') -Destination $dest -Recurse -Force
            } else {
              Copy-Item -Path (Join-Path $ex '*') -Destination $dest -Recurse -Force
            }
          }
        } elseif ($d.RootDir) {
          $srcRoot = Join-Path $ex $d.RootDir
          if (-not (Test-Path -LiteralPath $srcRoot)) { throw "archive did not contain root directory $($d.RootDir)" }
          Copy-Item -Path $srcRoot -Destination $dest -Recurse -Force
        } else {
          New-Item -ItemType Directory -Path $dest -Force | Out-Null
          Copy-Item -Path (Join-Path $ex '*') -Destination $dest -Recurse -Force
        }
      }
    }
    Say "  done: $($d.Dest)" 'Green'
  } catch {
    Write-Host "  FAILED $($d.Name): $($_.Exception.Message)" -ForegroundColor Red
    $script:failed++
  } finally {
    if (Test-Path -LiteralPath $tmpRoot) { Remove-Item -LiteralPath $tmpRoot -Recurse -Force -ErrorAction SilentlyContinue }
  }
}
if ($Check) {
  Say "`nCheck complete. Missing/unreachable items: $failed" $(if ($failed -eq 0) { 'Green' } else { 'Yellow' })
} else {
  Say "`nDone. failed=$failed. 手动项（PostgreSQL 自定义运行时、Ollama、真实材料）见 docs/INSTALL.md" $(if ($failed -eq 0) { 'Green' } else { 'Yellow' })
}
if ($failed -gt 0) { exit 1 }
