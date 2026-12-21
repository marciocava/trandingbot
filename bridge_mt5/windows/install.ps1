<#
Instala a ponte MT5 numa VPS Windows (plano B, sem Wine).

Pré-requisitos: MetaTrader 5 já instalado e logado uma vez na conta demo
(troca de senha obrigatória da XP já feita). Rode no PowerShell como
Administrador, logado com o usuário que vai ficar com o MT5 aberto:

  Set-ExecutionPolicy -Scope Process Bypass -Force
  .\install.ps1 -CoolifyIp 141.227.190.164 -BridgeToken "<token>" -Mt5Login 50321006 -Mt5Server XPMT5-DEMO

A senha do MT5 é pedida na tela (não fica no histórico do PowerShell).
Pode rodar de novo para atualizar a ponte ou trocar a configuração.
#>
param(
    [Parameter(Mandatory = $true)] [string]$CoolifyIp,
    [Parameter(Mandatory = $true)] [string]$BridgeToken,
    [Parameter(Mandatory = $true)] [string]$Mt5Login,
    [Parameter(Mandatory = $true)] [string]$Mt5Server,
    [string]$Mt5Path = "",
    [int]$Port = 8765,
    [string]$PythonVersion = "3.11.9",
    [string]$Branch = "main"
)

$ErrorActionPreference = "Stop"
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
$ProgressPreference = "SilentlyContinue"

$principal = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw "Rode este script no PowerShell como Administrador."
}
if ($BridgeToken.Length -lt 20) { throw "Use um BridgeToken com pelo menos 20 caracteres." }

$Root = "C:\trbot"
$PyDir = "$Root\python"
$Py = "$PyDir\python.exe"
New-Item -ItemType Directory -Force -Path $Root, "$Root\logs" | Out-Null

# 1. Senha do MT5, digitada na tela
$secure = Read-Host "Senha da conta MT5 $Mt5Login" -AsSecureString
$Mt5Password = [Runtime.InteropServices.Marshal]::PtrToStringAuto(
    [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure))
if (-not $Mt5Password) { throw "Senha vazia." }

# 2. Terminal MT5
if (-not $Mt5Path) {
    $found = Get-ChildItem -Path "C:\Program Files", "C:\Program Files (x86)" -Filter terminal64.exe `
        -Recurse -Depth 2 -ErrorAction SilentlyContinue | Select-Object -First 1
    if (-not $found) { throw "terminal64.exe não encontrado. Instale o MetaTrader 5 primeiro ou passe -Mt5Path." }
    $Mt5Path = $found.FullName
}
Write-Host "Terminal MT5: $Mt5Path"

# 3. Python do pacote oficial do NuGet (sem instalador, numa pasta só da ponte)
if (-not (Test-Path $Py)) {
    Write-Host "Baixando Python $PythonVersion ..."
    $zip = "$env:TEMP\python.$PythonVersion.zip"
    Invoke-WebRequest "https://api.nuget.org/v3-flatcontainer/python/$PythonVersion/python.$PythonVersion.nupkg" -OutFile $zip
    $tmp = "$env:TEMP\python-nupkg"
    if (Test-Path $tmp) { Remove-Item -Recurse -Force $tmp }
    Expand-Archive $zip -DestinationPath $tmp
    Copy-Item -Recurse -Force "$tmp\tools" $PyDir
    Remove-Item -Recurse -Force $tmp, $zip
}
& $Py -m pip install --upgrade --no-warn-script-location MetaTrader5
if ($LASTEXITCODE -ne 0) { throw "Falha ao instalar o pacote MetaTrader5." }

# 4. Código da ponte (o mesmo do container)
Invoke-WebRequest "https://raw.githubusercontent.com/marciocava/trandingbot/$Branch/bridge_mt5/app/bridge.py" `
    -OutFile "$Root\bridge.py"

# 5. Inicializador com a configuração. Contém a senha: só o usuário atual,
#    SYSTEM e Administradores podem ler.
function Quote([string]$v) { "'" + $v.Replace("'", "''") + "'" }
$launcher = @"
# Gerado por install.ps1. Não versionar: contém a senha do MT5.
`$env:MT5_LOGIN = $(Quote $Mt5Login)
`$env:MT5_PASSWORD = $(Quote $Mt5Password)
`$env:MT5_SERVER = $(Quote $Mt5Server)
`$env:MT5_PATH = $(Quote $Mt5Path)
`$env:MT5_SERVER_UTC_OFFSET_HOURS = '-3'
`$env:MT5_STARTUP_WAIT_S = '15'
`$env:BRIDGE_TOKEN = $(Quote $BridgeToken)
`$env:BRIDGE_HOST = '0.0.0.0'
`$env:BRIDGE_PORT = '$Port'
`$env:PYTHONIOENCODING = 'utf-8'
`$log = '$Root\logs\bridge.log'
while (`$true) {
    if ((Test-Path `$log) -and ((Get-Item `$log).Length -gt 20MB)) { Move-Item -Force `$log "`$log.old" }
    & '$Py' '$Root\bridge.py' *>> `$log
    Add-Content `$log "`$(Get-Date -Format s) ponte encerrou; reiniciando em 10 s"
    Start-Sleep -Seconds 10
}
"@
$launcherPath = "$Root\start-bridge.ps1"
Set-Content -Path $launcherPath -Value $launcher -Encoding UTF8
$acl = New-Object Security.AccessControl.FileSecurity
$acl.SetAccessRuleProtection($true, $false)
foreach ($who in @("$env:USERDOMAIN\$env:USERNAME", "NT AUTHORITY\SYSTEM", "BUILTIN\Administrators")) {
    $acl.AddAccessRule((New-Object Security.AccessControl.FileSystemAccessRule($who, "FullControl", "Allow")))
}
Set-Acl -Path $launcherPath -AclObject $acl

# 6. Tarefa agendada: sobe a ponte quando o usuário faz logon (o MT5 precisa
#    de uma sessão com área de trabalho, por isso não é um serviço).
$taskName = "trbot-mt5-bridge"
Unregister-ScheduledTask -TaskName $taskName -Confirm:$false -ErrorAction SilentlyContinue
$action = New-ScheduledTaskAction -Execute "powershell.exe" `
    -Argument "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$launcherPath`""
$trigger = New-ScheduledTaskTrigger -AtLogOn -User "$env:USERDOMAIN\$env:USERNAME"
$settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1)
Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger -Settings $settings `
    -RunLevel Limited -User "$env:USERDOMAIN\$env:USERNAME" | Out-Null

# 7. Firewall: a porta só abre para o servidor do Coolify
$ruleName = "trbot MT5 bridge"
Get-NetFirewallRule -DisplayName $ruleName -ErrorAction SilentlyContinue | Remove-NetFirewallRule
New-NetFirewallRule -DisplayName $ruleName -Direction Inbound -Protocol TCP -LocalPort $Port `
    -RemoteAddress $CoolifyIp -Action Allow | Out-Null

# 8. Sobe agora
Get-Process terminal64 -ErrorAction SilentlyContinue | Stop-Process -Force
Stop-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
Start-ScheduledTask -TaskName $taskName

Write-Host ""
Write-Host "Ponte instalada. Log: $Root\logs\bridge.log"
Write-Host "Teste local em ~1 min:  Invoke-RestMethod http://127.0.0.1:$Port/health -Headers @{'X-Bridge-Token'='<token>'}"
Write-Host "No Coolify (recurso principal): MT5_BRIDGE_URL=http://<IP desta VPS>:$Port e o mesmo MT5_BRIDGE_TOKEN."
Write-Host "Configure o logon automático (Sysinternals Autologon) para a ponte voltar sozinha após reiniciar."
