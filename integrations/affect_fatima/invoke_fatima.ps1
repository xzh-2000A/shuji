param(
    [ValidateSet('progress','threat','neutral')][string]$Signal,
    [string]$InputFile
)
$ErrorActionPreference = 'Stop'
$probeDir = $PSScriptRoot
$repo = Split-Path -Path (Split-Path -Path $PSScriptRoot -Parent) -Parent
$engineDir = Join-Path $repo '.local\g2\fatima\engine\FAtiMA-Engine\netstandard2.0'
if (-not (Test-Path -LiteralPath $engineDir)) { throw "FAtiMA engine runtime not materialized: $engineDir" }
Get-ChildItem -LiteralPath $engineDir -Filter '*.dll' | ForEach-Object { try { [void][System.Reflection.Assembly]::LoadFrom($_.FullName) } catch { } }
$refs = @(Get-ChildItem -LiteralPath (Join-Path $PSHOME 'ref') -Filter '*.dll' | ForEach-Object FullName)
$refs += @(Get-ChildItem -LiteralPath $engineDir -Filter '*.dll' | ForEach-Object FullName)
Add-Type -Path (Join-Path $probeDir 'FatimaBridge.cs') -ReferencedAssemblies $refs -ErrorAction Stop
if ($InputFile) { exit ([HuijiFatimaBridge]::Main(@('--input', $InputFile))) }
if (-not $Signal) { throw 'Signal or InputFile is required' }
exit ([HuijiFatimaBridge]::Main(@($Signal)))
