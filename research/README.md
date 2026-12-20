# Pesquisa

Estudos que leem o histórico do TimescaleDB. Na Fase 1, o estudo de correlação
que define se Nasdaq, BTC e DXY entram como filtros (e com quais limites).

```bash
pip install -e libs/core -e research
DATABASE_URL=postgresql://... correlation-study --start 2025-01-01 --out research/output
```

O relatório sai em `research/output/` (fora do git). Limites das fontes
gratuitas: o Yahoo guarda só ~30 dias de NQ e DXY em 1 min e 60 dias em 5 min,
então o estudo de 1 min cobre o período em que o coletor está ligado. Para
uma janela longa, use `--timeframe H1 --minutes 60`.
