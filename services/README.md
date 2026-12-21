# Serviços

| Pasta | Fase | Estado |
|---|---|---|
| `collector_market/` | 1 | pronto: histórico e sincronização de candles |
| `collector_news/` | 2 | a fazer: RSS, calendário e LLM de sentimento |
| `strategy_engine/` | 3 | a fazer: pilares, score e decisão |
| `trader/` | 4 | ordens na conta demo: teste manual e registro dos negócios |
| `risk_manager/` | 4 | a fazer: limites e kill switch |
| `api/` | 4 | a fazer: API e painel |

Cada serviço é um pacote Python com o próprio `pyproject.toml` e `Dockerfile`,
e usa `libs/core` para banco, Redis, modelos e logging.
