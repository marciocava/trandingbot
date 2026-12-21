# Atualiza o codigo da ponte MT5 ja instalada (sem pedir senha nem token).
# Rode no PowerShell como Administrador. Arquivo so em ASCII de proposito.
param([string]$Branch = "main")
$ErrorActionPreference = "Stop"
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
$ProgressPreference = "SilentlyContinue"

$Root = "C:\trbot"
$Task = "trbot-mt5-bridge"
if (-not (Test-Path "$Root\start-bridge.ps1")) { throw "Ponte nao instalada. Rode o install.ps1 primeiro." }

$new = "$Root\bridge.new.py"
Invoke-WebRequest "https://raw.githubusercontent.com/marciocava/trandingbot/$Branch/bridge_mt5/app/bridge.py" -OutFile $new
& "$Root\python\python.exe" -m py_compile $new
if ($LASTEXITCODE -ne 0) { throw "O arquivo baixado veio com erro. A ponte atual continua como estava." }

Stop-ScheduledTask -TaskName $Task -ErrorAction SilentlyContinue
# So o Python da ponte, nao outros
Get-Process python -ErrorAction SilentlyContinue | Where-Object { $_.Path -like "$Root\*" } | Stop-Process -Force
Start-Sleep -Seconds 2
if (Test-Path "$Root\bridge.py") { Copy-Item -Force "$Root\bridge.py" "$Root\bridge.old.py" }
Move-Item -Force $new "$Root\bridge.py"
Start-ScheduledTask -TaskName $Task

Write-Host "Aguardando o MetaTrader conectar (ate 3 minutos)..."
for ($i = 0; $i -lt 36; $i++) {
    Start-Sleep -Seconds 5
    try {
        $h = Invoke-RestMethod "http://127.0.0.1:8765/health" -TimeoutSec 8
        if ($h.ok) { Write-Host "PRONTO: ponte atualizada e conectada." -ForegroundColor Green; exit 0 }
    } catch { }
}
Write-Host "A ponte ainda nao conectou. Ultimas linhas do log:" -ForegroundColor Yellow
Get-Content "$Root\logs\bridge.log" -Tail 15
exit 1
