-- Pesquisa de variações com período de prova separado (ver services/trader/trader/backtest.py).
-- recent_* passa a ser o período de prova.
ALTER TABLE bot_backtests
  ADD COLUMN IF NOT EXISTS recent_trades integer NOT NULL DEFAULT 0,
  ADD COLUMN IF NOT EXISTS status        text    NOT NULL DEFAULT 'reprovada',
  ADD COLUMN IF NOT EXISTS chosen_ok     boolean NOT NULL DEFAULT false,
  ADD COLUMN IF NOT EXISTS params        jsonb   NOT NULL DEFAULT '{}',
  ADD COLUMN IF NOT EXISTS grid_version  integer NOT NULL DEFAULT 0;
