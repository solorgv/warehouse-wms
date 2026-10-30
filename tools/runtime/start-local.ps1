param(
  [Parameter(Mandatory=$true)][ValidateSet('wms')][string]$App,
  [Parameter(Mandatory=$true)][string]$Data,
  [int]$Port=0,
  [switch]$Demo
)
$ErrorActionPreference='Stop'
$platformRoot=[IO.Path]::GetFullPath((Join-Path $PSScriptRoot '../..'))
$dataRoot=(Resolve-Path -LiteralPath $Data).Path
if (-not $Port) { $Port=if($App -eq 'wms'){8768}else{8770} }
if($Port -lt 1024 -or $Port -gt 65535){throw 'Invalid local port'}
if($Demo -and $App -ne 'wms'){throw 'Demo applies only to WMS'}
$pythonWindowless=Join-Path $platformRoot '.venv/Scripts/pythonw.exe'
$hostScript=Join-Path $PSScriptRoot 'service_host.py'
if(-not(Test-Path -LiteralPath $pythonWindowless)){throw 'Run python dev.py bootstrap first'}
if(Get-NetTCPConnection -State Listen -LocalPort $Port -ErrorAction SilentlyContinue){throw "Port $Port is already in use; existing processes were preserved"}
foreach($value in @($hostScript,$dataRoot)){if($value.Contains('"') -or $value.Contains("`n")){throw 'Invalid argument path'}}
$argumentText='-X utf8 "'+$hostScript+'" --app '+$App+' --port '+$Port+' --data "'+$dataRoot+'"'
if($Demo){$argumentText+=' --demo'}
# Explorer owns this launch; a completed chat command does not own the service.
# pythonw and show=0 prevent a console window. Logs are redirected in service_host.
$windowsShell=New-Object -ComObject Shell.Application
$windowsShell.ShellExecute($pythonWindowless,$argumentText,$platformRoot,'open',0)
[Runtime.InteropServices.Marshal]::ReleaseComObject($windowsShell) | Out-Null
$health=$null
for($attempt=0;$attempt -lt 40;$attempt++){
  try{$health=Invoke-RestMethod -Uri ('http://127.0.0.1:'+$Port+'/api/health') -TimeoutSec 1;if($health.ok){break}}catch{}
  Start-Sleep -Milliseconds 250
}
if(-not $health.ok){throw 'Service did not become healthy; inspect .local/run logs'}
@{ok=$true;app=$App;url=('http://127.0.0.1:'+$Port+'/');launcher='windows_shell_windowless';health=$health} | ConvertTo-Json -Depth 4
