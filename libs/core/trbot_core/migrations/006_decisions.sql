-- Stop móvel e o motivo de cada decisão do robô.
ALTER TABLE bot_orders ADD COLUMN IF NOT EXISTS trail_points double precision NOT NULL DEFAULT 0;

-- Uma linha por candle que rompeu o canal, com entrada ou recusa.
CREATE TABLE IF NOT EXISTS bot_decisions (
  ts           timestamptz NOT NULL,  -- fechamento do candle
  strategy     text        NOT NULL,
  root         text        NOT NULL,
  side         text        NOT NULL,
  accepted     boolean     NOT NULL,
  reason       text        NOT NULL,
  volume_ratio double precision,      -- volume / média dos 20 candles anteriores
  macro        text        NOT NULL DEFAULT '',
  PRIMARY KEY (strategy, root, ts)
);
