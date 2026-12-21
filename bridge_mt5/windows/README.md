# Ponte MT5 numa VPS Windows (plano B)

Decisão de 21/12/2026: o MT5 sob Wine abria mas não respondia (`-10003`), então
a ponte roda numa VPS Windows, sem Wine. O resto do robô continua no Coolify e
fala com a ponte pela internet, com token e firewall liberado só para o IP do
Coolify.

## 1. Contratar a VPS

- Windows Server 2022, 2 vCPU e 4 GB de RAM bastam.
- Região **São Paulo**, para ficar perto da B3 e da XP.
- Acesso por Área de Trabalho Remota (RDP).

## 2. Instalar e logar o MetaTrader 5 (pela Área de Trabalho Remota)

1. Instale o MetaTrader 5 da XP (ou o da MetaQuotes) na VPS.
2. Faça login na conta demo, servidor `XPMT5-DEMO`, marcando "Salvar senha".
   Se a XP pedir troca de senha, faça agora.
3. Em **Ferramentas > Opções > Gráficos**, ponha "Máx. barras no gráfico" em
   **Ilimitado** (é o que define quanto histórico a ponte consegue ler).
4. Abra um gráfico de `WIN$` e um de `WDO$` uma vez, para o terminal baixar o histórico.

## 3. Instalar a ponte

No PowerShell **como Administrador**, logado com o mesmo usuário do MT5:

```powershell
Set-ExecutionPolicy -Scope Process Bypass -Force
Invoke-WebRequest https://raw.githubusercontent.com/marciocava/trandingbot/main/bridge_mt5/windows/install.ps1 -OutFile $env:TEMP\install.ps1
& $env:TEMP\install.ps1 -CoolifyIp 141.227.190.164 -BridgeToken "<o mesmo MT5_BRIDGE_TOKEN do Coolify>" -Mt5Login <número da conta> -Mt5Server XPMT5-DEMO
```

O script pede a senha do MT5 na tela e então:

- baixa o Python (pacote oficial do NuGet) para `C:\trbot\python` e instala o pacote `MetaTrader5`;
- baixa `bridge.py` deste repositório para `C:\trbot`;
- grava `C:\trbot\start-bridge.ps1` com a configuração (só o seu usuário e administradores leem, porque tem a senha);
- cria a tarefa agendada `trbot-mt5-bridge`, que sobe a ponte no seu logon e a reinicia se cair;
- abre a porta 8765 no firewall **só para o IP do Coolify**;
- inicia a ponte. Log em `C:\trbot\logs\bridge.log`.

### Atualizar a ponte

Depois de uma mudança no código, no PowerShell **como Administrador** (não pede senha nem token):

```powershell
Set-ExecutionPolicy -Scope Process Bypass -Force
Invoke-WebRequest https://raw.githubusercontent.com/marciocava/trandingbot/main/bridge_mt5/windows/update.ps1 -OutFile $env:TEMP\update.ps1
& $env:TEMP\update.ps1
```

O MetaTrader fecha e abre de novo em cerca de 1 minuto.

### Ordens

A ponte envia ordens **só em conta demo**: antes de cada envio ela lê `trade_mode` da
conta logada e recusa se não for `0`. Limite de 1 contrato por ordem
(`BRIDGE_MAX_VOLUME`), stop obrigatório e uma posição por ativo. Se a ordem for
recusada por "Algo Trading desligado", clique no botão **Algo Trading** do
MetaTrader; se for por "ordens via Python", desmarque essa opção em
**Ferramentas > Opções > Expert Advisors**.

## 4. Logon automático

O MT5 precisa de uma sessão de usuário aberta. Para a ponte voltar sozinha
depois de um reinício da VPS, use o
[Autologon da Microsoft (Sysinternals)](https://learn.microsoft.com/sysinternals/downloads/autologon)
com o usuário e a senha do Windows. Ao sair da Área de Trabalho Remota, use
"Desconectar" (fechar a janela), não "Sair", senão a sessão fecha e a ponte para.

## 5. Ligar no Coolify

No recurso principal (robô):

- `MT5_BRIDGE_URL` = `http://<IP da VPS Windows>:8765`
- `MT5_BRIDGE_TOKEN` = o mesmo token usado no script

Depois, Redeploy. O recurso da ponte sob Wine no Coolify pode ser parado ou
apagado, para liberar memória.

## Conferir

Na VPS Windows:

```powershell
Invoke-RestMethod http://127.0.0.1:8765/health -Headers @{'X-Bridge-Token'='<token>'}
Get-Content C:\trbot\logs\bridge.log -Tail 20
```

Conectado, o `/health` mostra `ok: True`, o servidor `XPMT5-DEMO` e
`trade_mode: 0` (demo). O log do `collector-market` no Coolify passa a mostrar
`sincronizado` para `WIN$` e `WDO$`.

**Limitação conhecida:** o tráfego entre o Coolify e a ponte é HTTP sem
criptografia (protegido por token e firewall). Antes da conta real, vale
colocar os dois numa rede privada (por exemplo Tailscale ou WireGuard).
