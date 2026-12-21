# trandingbot

Robô de algotrading para Mini Índice (WIN) e Mini Dólar (WDO), combinando
sinal técnico, correlação com Nasdaq futuro, Bitcoin e DXY, e sentimento de
notícias. O plano completo está no documento "Plano do robô de algotrading
WIN/WDO" do projeto.

**Estado: Fase 1 (fundação e dados).** Nada aqui envia ordens.

## Estrutura

```
docker-compose.yml        # serviços Linux para o Coolify
docker-compose.dev.yml    # extra local: ponte MT5 falsa e portas em 127.0.0.1
config/instruments.yaml   # ativos, tempos gráficos e quanto histórico buscar
libs/core/                # trbot_core: modelos, banco, Redis, logging, calendário B3
services/
  collector_market/       # coleta e grava candles (Fase 1)
bridge_mt5/               # ponte MT5 sob Wine, recurso separado no Coolify
research/                 # estudo de correlação (Fase 1), backtest (Fase 3)
tests/
```

## Dados coletados

| Ativo | Fonte | Tempos gráficos | Observação |
|---|---|---|---|
| WIN$, WDO$ | MT5 da corretora, via `bridge_mt5` | M1, M5, H1 | série contínua; histórico depende da corretora |
| BTCUSDT | REST público da Binance | M1, H1 | 2 anos de backfill |
| NQ=F, DX-Y.NYB, ^TNX | Yahoo (yfinance) | M1, M5, H1 | atrasado; Yahoo só guarda ~30 dias de M1 e 60 de M5, o coletor acumula a partir daí |

Tudo vai para a hypertable `candles` do TimescaleDB (horários em UTC, chave
`source, symbol, timeframe, ts`, compressão depois de 30 dias). O coletor:

1. aplica as migrações (`libs/core/trbot_core/migrations`);
2. na primeira vez, busca `backfill_days` de histórico de cada ativo;
3. a cada `poll_seconds` continua de onde parou, grava só candles fechados e
   publica os recentes no Redis em `market:candles:<fonte>:<ativo>:<tf>`,
   guardando o horário do último em `market:last:...` (o risk-manager usará
   isso para detectar feed parado).

Uma fonte que falha não derruba as outras; o erro vai para o log em JSON.

## Rodar localmente

```bash
cp .env.example .env
docker compose -f docker-compose.yml -f docker-compose.dev.yml up --build
```

A ponte falsa gera WIN$/WDO$ sintéticos para testar o pipeline sem corretora.

Comandos úteis do coletor (dentro do container ou com `pip install -e libs/core -e services/collector_market`):

```bash
collector-market migrate
collector-market backfill --source binance --symbol BTCUSDT --timeframe M1 --start 2025-01-01
collector-market run
```

## Testes

```bash
pip install -r requirements-dev.txt
ruff check . && pytest
# testes de banco: suba um TimescaleDB e defina
TEST_DATABASE_URL=postgresql://trbot:test@localhost:5432/trbot pytest
```

O CI (GitHub Actions) roda lint, testes com TimescaleDB e o build da imagem.

## Deploy no Coolify

1. **Compose principal:** recurso Docker Compose no projeto "My first project",
   ambiente production, repositório `marciocava/trandingbot`, branch `main`,
   arquivo `docker-compose.yml`. Variáveis obrigatórias: `POSTGRES_PASSWORD`.
   Opcionais: `MT5_BRIDGE_URL`, `MT5_BRIDGE_TOKEN`, `BINANCE_BASE_URL`, `LOG_LEVEL`.
2. **Ponte MT5:** roda numa VPS Windows (plano B, ver
   [bridge_mt5/windows/README.md](bridge_mt5/windows/README.md)); no principal,
   `MT5_BRIDGE_URL=http://<IP da VPS Windows>:8765`. A alternativa sob Wine é outro recurso Docker Compose com `bridge_mt5/docker-compose.yml`
   (Base Directory `/bridge_mt5`, Compose Location `/docker-compose.yml`).
   Variáveis: `MT5_LOGIN`, `MT5_PASSWORD`, `MT5_SERVER` da conta **demo**
   (podem apontar para Shared Variables, ex. `{{environment.MT5_LOGIN}}`) e
   o mesmo `MT5_BRIDGE_TOKEN` do principal. A ponte entra na rede `coolify`
   do servidor com o alias fixo `trbot-mt5-bridge` (o nome do container muda a
   cada deploy, o alias não). No principal, ligue "Connect to Predefined
   Network" e use `MT5_BRIDGE_URL=http://trbot-mt5-bridge:8765`; na ponte,
   deixe essa opção desligada. Detalhes em
   [bridge_mt5/README.md](bridge_mt5/README.md).
3. Sem a ponte configurada, o coletor simplesmente pula WIN$/WDO$.

Antes de cadastrar a senha da corretora, coloque o painel do Coolify atrás de
HTTPS e feche a porta 8000 no firewall (ver plano).

## Estudo de correlação

Ver [research/README.md](research/README.md). Gera um relatório markdown com
correlação por janela do pregão, lead-lag de -15 a +15 barras e estabilidade
mês a mês para WIN x NQ, WIN x BTC e WDO x DXY.
