-- Ordens e negócios do robô na conta demo.

-- Cada tentativa de ordem, inclusive as recusadas.
CREATE TABLE IF NOT EXISTS bot_orders (
  id         text        PRIMARY KEY,
  ts         timestamptz NOT NULL DEFAULT now(),
  strategy   text        NOT NULL,  -- teste, ...
  root       text        NOT NULL,  -- WIN, WDO
  side       text        NOT NULL,  -- buy, sell
  volume     double precision NOT NULL,
  sl_points  double precision NOT NULL,
  tp_points  double precision NOT NULL DEFAULT 0,
  status     text        NOT NULL DEFAULT 'enviando',  -- enviando, executada, recusada, incerta
  position_id bigint,
  symbol     text,
  price      double precision,
  message    text
);

-- Negócios lidos do MT5 (a fonte da verdade do resultado).
CREATE TABLE IF NOT EXISTS bot_deals (
  ticket      bigint      PRIMARY KEY,
  position_id bigint      NOT NULL,
  ts          timestamptz NOT NULL,
  symbol      text        NOT NULL,
  side        text        NOT NULL,
  entry       text        NOT NULL,  -- in, out
  volume      double precision NOT NULL,
  price       double precision NOT NULL,
  profit      double precision NOT NULL,
  costs       double precision NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS bot_deals_ts ON bot_deals (ts);
CREATE INDEX IF NOT EXISTS bot_deals_position ON bot_deals (position_id);
