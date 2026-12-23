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
  collector_market/       # coleta candles (run) e dados macro (macro)
grafana/                  # painel de decisão: Dockerfile, provisioning e gerador do JSON
config/calendar.yaml      # datas fixas da agenda (Copom, FOMC)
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
| DI1F28, DI1F31 | MT5, via ponte | M1, M5, H1 | curva de juros; contratos com vencimento, trocar o ano em `instruments.yaml` todo dezembro |
| PETR4, VALE3, ITUB4, BBDC4, BBAS3 | MT5, via ponte | M1, M5, H1 | pesos-pesados do Ibovespa |
| ES=F, CL=F, BZ=F, TIO=F, USDBRL=X | Yahoo | M1 a H1 | S&P futuro, petróleo WTI e Brent, minério de ferro, dólar à vista |

Dados macro (`collector-market macro`, serviço `collector-macro`), tabelas `econ_events`,
`macro_series` e `macro_expectations`:

| Dado | Fonte | Ritmo |
|---|---|---|
| Agenda EUA (CPI, PCE, Payroll, PIB...) com consenso e anterior | Forex Factory (feed JSON semanal) | 1 h |
| Agenda Brasil (IPCA, IPCA-15, PIB, PNAD, PMS, PMC, PIM) | API de calendário do IBGE | 6 h |
| Copom, ata do Copom, FOMC | `config/calendar.yaml` | 1 dia |
| Selic meta, IPCA, IPCA-15 | SGS do Banco Central | 1 h |
| PTAX de cada boletim (10h, 11h, 12h, 13h e fechamento) | Olinda/BCB | 10 min |
| Mediana do Focus para o IPCA de cada mês | Olinda/BCB | 12 h |

A view `v_ipca_surpresa` compara o IPCA divulgado com o último Focus antes da
divulgação. O feed gratuito do Forex Factory não traz o número divulgado dos
EUA; a surpresa americana fica para uma fonte paga.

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
   Sobe também `collector-macro` e `grafana` (ver "Painel de decisão").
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

## Painel de decisão (Grafana)

O serviço `grafana` sobe com a fonte de dados e o painel já configurados
(pasta "Robô WIN/WDO", painel "Painel de decisão: WIN e WDO", que também é a
página inicial). Seções:

- **Agora:** fase do pregão, Selic, PTAX, próximos eventos de alto impacto,
  placar de variação do período e DI em pontos-base;
- **Mapa de risco do dia:** agenda Brasil/EUA filtrável por país e impacto, e
  IPCA x Focus;
- **WIN** x Nasdaq/S&P/Bitcoin, x pesos-pesados, x DI, x commodities;
- **WDO** x DXY/dólar à vista/Bitcoin, x boletins da PTAX, x DI;
- **Correlação móvel** dos retornos de cada par (janela escolhida no topo);
- **Bitcoin.**

Os gráficos marcam os eventos de alto impacto e as janelas do pregão (9h
futuros, 10h à vista, abertura de Nova York já ajustada ao horário de verão
americano). Fluxo por corretora no Times & Trades ainda não entra: a ponte MT5
não recebe essa informação.

No Coolify, o endereço do painel é gerado pelo `SERVICE_URL_GRAFANA_3000` e a
senha do usuário `admin` fica em Environment Variables como
`SERVICE_PASSWORD_GRAFANA`. Localmente: http://127.0.0.1:3000 (admin/admin).

Para mudar o painel, edite `grafana/build_dashboard.py` e rode
`python grafana/build_dashboard.py` (um teste confere que o JSON está em dia).
Mudanças feitas na tela do Grafana não são salvas no repositório.

## Estratégia: rompimento de topo e fundo com volume

`rompimento_volume`, em `services/trader/trader/strategies.py`. Avalia cada candle de 5 min fechado:

| Regra | Como está no código |
|---|---|
| Canal | máxima e mínima dos 20 candles anteriores; no começo do dia, completa com os do pregão anterior |
| Gatilho | fecha além do nível mais a folga (20 pontos no WIN, 1,5 no WDO), ou fecha além do nível com candle de força (corpo de 60% da amplitude) |
| Volume | pelo menos 1,3x ou 1,5x a média dos 20 anteriores; a pesquisa escolhe |
| Horário | candle fechado das 9h15 às 11h45 e das 14h às 16h30 |
| Nasdaq ou DXY contra | exige volume de 2x (com 1 contrato não há como reduzir a mão pela metade). Usa a última hora; sem dado, é neutro |
| Notícias | não entra a 15 min de evento de alto impacto da agenda (BRL e USD). Manchetes ainda não são coletadas |
| Stop | outro lado do candle ou 1,5x ATR; a pesquisa escolhe. Respeita o mínimo e o máximo de cada ativo |
| Saída | sem alvo. Ao ganhar o equivalente ao risco (1:1), o stop vai para a entrada e passa a seguir o preço |
| Limites | uma operação por dia e por ativo; `TRADER_DAILY_LOSS` fecha tudo e para até o dia seguinte |

A realização parcial no 1:1 não existe: exige pelo menos 2 contratos, e a ponte aceita 1.

Cada rompimento vira uma linha em `bot_decisions` com o motivo da entrada ou da recusa, visível no
painel "Placar do robô". O stop móvel precisa da ponte atualizada (`update.ps1`); com a ponte antiga
esta estratégia não entra. Para observar na demo mesmo sem aprovação no backtest:
`TRADER_AUTO=rompimento_volume:WIN,rompimento_volume:WDO`.

## Alvo por suporte e resistência (versões `_sr`)

Toda estratégia de alvo fixo tem uma versão `_sr` (ex. `bitcoin_sr`): mesma entrada, mesma variação
escolhida pela pesquisa, mas com o alvo ajustado. A `rompimento_volume` não tem alvo e fica de fora.

- Olha os últimos 60 candles de 1 hora já fechados da série contínua, montados com os M5 do banco.
- Topo é o candle com máxima maior que a dos dois vizinhos; fundo, com mínima menor. O nível só vale
  depois que o vizinho seguinte fecha.
- Venda usa o suporte mais próximo abaixo do fechamento do candle do sinal; compra, a resistência acima.
- O alvo vem para antes do nível (folga de 60 pontos no WIN, 2 no WDO), e nunca é esticado.
- Nível a menos de 0,8 do stop: não entra naquele candle. Se o sinal continuar valendo no próximo, avalia de novo.

## Versões com stop móvel (`_movel`) e de 15 minutos (`_15m`)

- `bitcoin_movel` e `mercados_fora_1h_movel`: mesma entrada, variação e alvo da original. Quando o ganho chega ao
  tamanho do risco, o stop vai para a entrada e passa a seguir o preço. Precisa da ponte com stop móvel.
- `bitcoin_15m`, `mercados_fora_1h_15m` e `rompimento_volume_15m`: decidem só quando um candle de 15 min fecha
  (montado com os M5). Stop, alvo e stop móvel continuam nos candles de 5 min. A variação é escolhida à parte.

## Regras do M5: filtro de tendência e stop móvel

Valem para todas as estratégias do robô. `TRADER_REGRAS_M5=false` desliga.

- **Tendência:** médias exponenciais de 21 e 50 dos últimos 100 candles M5 fechados. Alta: fechamento e média de 21
  acima da de 50, só compra. Baixa: o inverso, só venda. Fora disso, não abre posição.
- **Stop móvel:** com 300 pontos de ganho no WIN (6 no WDO), o stop passa a seguir o preço a 250 pontos (4 no WDO),
  a cada volta do robô (cerca de 10 s). Nunca recua nem fica pior que a entrada. Vale para toda posição aberta.
- O stop inicial e o alvo continuam os da estratégia. Na `rompimento_volume`, substitui o stop móvel próprio.
- No backtest, cada estratégia tem uma versão `_ema` com estas regras. O caminho do preço dentro do candle é suposto,
  então o resultado do stop móvel é aproximado.

## Usar uma versão

Troque o nome em `TRADER_AUTO`: `bitcoin_sr:WIN` no lugar de `bitcoin:WIN`. Duas versões da mesma estratégia
no mesmo ativo são recusadas. O "Placar do robô" compara o backtest de cada versão com a original.

## Estudo de correlação

Ver [research/README.md](research/README.md). Gera um relatório markdown com
correlação por janela do pregão, lead-lag de -15 a +15 barras e estabilidade
mês a mês para WIN x NQ, WIN x BTC e WDO x DXY.
