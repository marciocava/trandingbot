CREATE EXTENSION IF NOT EXISTS timescaledb;

-- Um candle por (fonte, ativo, tempo gráfico, abertura). ts sempre em UTC.
CREATE TABLE IF NOT EXISTS candles (
  ts          timestamptz      NOT NULL,
  source      text             NOT NULL,  -- mt5, binance, yahoo
  symbol      text             NOT NULL,  -- WIN$, WDO$, BTCUSDT, NQ=F ...
  timeframe   text             NOT NULL,  -- M1, M5 ...
  open        double precision NOT NULL,
  high        double precision NOT NULL,
  low         double precision NOT NULL,
  close       double precision NOT NULL,
  volume      double precision NOT NULL DEFAULT 0,
  tick_volume double precision,
  PRIMARY KEY (source, symbol, timeframe, ts)
);

SELECT create_hypertable('candles', 'ts', chunk_time_interval => INTERVAL '7 days', if_not_exists => TRUE);

ALTER TABLE candles SET (
  timescaledb.compress,
  timescaledb.compress_segmentby = 'source, symbol, timeframe',
  timescaledb.compress_orderby = 'ts DESC'
);
SELECT add_compression_policy('candles', INTERVAL '30 days', if_not_exists => TRUE);
