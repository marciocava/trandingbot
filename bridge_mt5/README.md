# Ponte MT5

Único processo que conversa com o MetaTrader 5. O resto do sistema só fala com
ela (HTTP para histórico na Fase 1; Redis para ordens a partir da Fase 4).

## Como roda

> **21/12/2026: a ponte foi para uma VPS Windows (plano B).** Sob Wine o terminal
> abria mas não respondia (`-10003`). Passo a passo em [windows/README.md](windows/README.md).
> O container Wine abaixo fica como referência.

Decisão de 20/12/2026: MT5 sob **Wine num container** na VPS do Coolify. Plano B:
VPS Windows Server 2022 rodando `app/bridge.py` direto com o Python do Windows.

O container (ver `Dockerfile` e `entrypoint.sh`):

1. sobe um X virtual (Xvfb);
2. na primeira execução baixa e instala o terminal MT5 no volume `mt5-wine`;
3. inicia `bridge.py` com o Python do Windows (pacote oficial `python` do NuGet, descompactado em `C:\Python`, sem instalador); o pacote `MetaTrader5` abre o terminal e faz login com `MT5_LOGIN`/`MT5_PASSWORD`/`MT5_SERVER`.

Se a corretora exigir o instalador próprio, aponte `MT5_SETUP_URL` para ele.
Para ver a tela do terminal (login manual, aceitar termos), defina
`VNC_PASSWORD` e use um túnel SSH até a porta 5900 do container; nunca publique
essa porta.

## API (Fase 1)

| Rota | Descrição |
|---|---|
| `GET /health` | terminal conectado, servidor, login, `trade_mode` (0 = demo) |
| `GET /rates?symbol=WIN$&timeframe=M1&start=...&end=...` | candles em `[start, end)`, horários em UTC, até 31 dias por pedido |

`timeframe`: M1, M5, M15, H1, D1. Se `BRIDGE_TOKEN` estiver definido, `/rates`
exige o header `X-Bridge-Token`.

**Fuso:** o MT5 entrega o horário no relógio do servidor da corretora. Para a
B3 isso costuma ser Brasília (`MT5_SERVER_UTC_OFFSET_HOURS=-3`). Confira na
corretora escolhida comparando o primeiro candle do dia com a abertura do
pregão (09:00 em Brasília = 12:00 UTC).

**Histórico:** quanto histórico de 1 min existe depende da corretora e do
"Máx. barras no gráfico" do terminal (Ferramentas > Opções > Gráficos); ponha
"Ilimitado".

## Desenvolvimento sem corretora

`MT5_FAKE=1 python app/bridge.py` serve candles sintéticos com a mesma API.
O `docker-compose.dev.yml` da raiz já sobe essa versão.
