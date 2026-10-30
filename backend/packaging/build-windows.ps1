param([string]$Python = 'python')
$ErrorActionPreference = 'Stop'
$repositoryRoot = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '../../..')).Path
& $Python (Join-Path $repositoryRoot 'dev.py') package windows
if ($LASTEXITCODE -ne 0) { throw 'Windows executable build failed' }
Get-FileHash -LiteralPath (Join-Path $repositoryRoot 'dist/wms/windows/WarehouseOS.exe') -Algorithm SHA256
