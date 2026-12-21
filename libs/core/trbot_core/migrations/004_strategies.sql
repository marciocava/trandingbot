-- Backtest e controle do robô automático.

CREATE TABLE IF NOT EXISTS bot_backtests (
  strategy             text NOT NULL,
  root                 text NOT NULL,
  ran_at               timestamptz NOT NULL DEFAULT now(),
  first_day            date,
  last_day             date,
  trades               integer NOT NULL,
  wins                 integer NOT NULL,
  result               double precision NOT NULL,  -- R$ líquido, 1 contrato
  recent_result        double precision NOT NULL,  -- só o terço mais recente
  profit_factor        double precision,
  recent_profit_factor double precision,
  max_drawdown         double precision NOT NULL,
  approved             boolean NOT NULL,
  PRIMARY KEY (strategy, root)
);

CREATE TABLE IF NOT EXISTS bot_backtest_trades (
  strategy text NOT NULL,
  root     text NOT NULL,
  entry_ts timestamptz NOT NULL,
  exit_ts  timestamptz NOT NULL,
  side     text NOT NULL,
  entry    double precision NOT NULL,
  exit     double precision NOT NULL,
  reason   text NOT NULL,
  result   double precision NOT NULL,
  PRIMARY KEY (strategy, root, entry_ts)
);

CREATE TABLE IF NOT EXISTS bot_state (
  key        text PRIMARY KEY,
  value      text NOT NULL,
  updated_at timestamptz NOT NULL DEFAULT now()
);

-- Uma linha por operação do robô na demo: entrada, saída e resultado somados.
CREATE OR REPLACE VIEW v_bot_trades AS
SELECT
  d.position_id,
  coalesce(o.strategy, 'desconhecida')                AS strategy,
  min(d.symbol)                                       AS symbol,
  min(d.ts) FILTER (WHERE d.entry = 'in')             AS entry_ts,
  max(d.ts) FILTER (WHERE d.entry = 'out')            AS exit_ts,
  min(d.side) FILTER (WHERE d.entry = 'in')           AS side,
  avg(d.price) FILTER (WHERE d.entry = 'in')          AS entry_price,
  avg(d.price) FILTER (WHERE d.entry = 'out')         AS exit_price,
  sum(d.profit + d.costs)                             AS result
FROM bot_deals d
LEFT JOIN bot_orders o ON o.position_id = d.position_id
GROUP BY d.position_id, o.strategy;
