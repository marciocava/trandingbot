-- Fase 1b: dados macro para o painel de decisão (Grafana).

-- Agenda econômica (Brasil, EUA e outros). ts em UTC.
-- impact: High, Medium, Low, Holiday. forecast/previous/actual em texto, como a
-- fonte publica ("0.4%", "101.6", "-20.1B").
CREATE TABLE IF NOT EXISTS econ_events (
  source      text        NOT NULL,  -- forexfactory, ibge, fixed
  event_key   text        NOT NULL,  -- único dentro da fonte
  ts          timestamptz NOT NULL,
  country     text        NOT NULL,  -- BRL, USD, EUR, CNY ...
  title       text        NOT NULL,
  impact      text        NOT NULL DEFAULT 'Medium',
  forecast    text,
  previous    text,
  actual      text,
  updated_at  timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (source, event_key)
);
CREATE INDEX IF NOT EXISTS econ_events_ts ON econ_events (ts);

-- Séries macro numéricas: Selic meta, IPCA, IPCA-15, PTAX (cada boletim) ...
-- series: selic_meta, ipca_mensal, ipca15_mensal, ptax_venda, ptax_compra
-- tag: detalhe opcional (ex. tipo de boletim da PTAX: Abertura, Intermediário, Fechamento)
CREATE TABLE IF NOT EXISTS macro_series (
  series  text             NOT NULL,
  ts      timestamptz      NOT NULL,
  value   double precision NOT NULL,
  tag     text             NOT NULL DEFAULT '',
  PRIMARY KEY (series, ts, tag)
);

-- Expectativas do Focus (BCB) para medir a surpresa de cada divulgação.
CREATE TABLE IF NOT EXISTS macro_expectations (
  indicator    text             NOT NULL,  -- IPCA
  ref_month    date             NOT NULL,  -- mês de referência (dia 1)
  survey_date  date             NOT NULL,  -- data da pesquisa Focus
  median       double precision NOT NULL,
  mean         double precision,
  respondents  integer,
  PRIMARY KEY (indicator, ref_month, survey_date)
);

-- Surpresa do IPCA: divulgado menos a mediana do último Focus anterior ao mês
-- seguinte ao de referência até o dia 8 (o IPCA sai por volta do dia 10 desse mês).
CREATE OR REPLACE VIEW v_ipca_surpresa AS
SELECT
  (s.ts AT TIME ZONE 'America/Sao_Paulo')::date AS mes,
  s.value                                      AS divulgado,
  e.median                                     AS consenso_focus,
  round((s.value - e.median)::numeric, 2)      AS surpresa
FROM macro_series s
LEFT JOIN LATERAL (
  SELECT median FROM macro_expectations x
  WHERE x.indicator = 'IPCA'
    AND x.ref_month = (s.ts AT TIME ZONE 'America/Sao_Paulo')::date
    AND x.survey_date < ((s.ts AT TIME ZONE 'America/Sao_Paulo')::date + INTERVAL '1 month 8 days')
  ORDER BY x.survey_date DESC LIMIT 1
) e ON true
WHERE s.series = 'ipca_mensal';

-- Fase do pregão de WIN/WDO num instante (horário de Brasília; a abertura de
-- Nova York segue o horário de verão americano sozinha).
CREATE OR REPLACE FUNCTION trbot_session_phase(at timestamptz DEFAULT now())
RETURNS text LANGUAGE sql STABLE AS $$
  WITH t AS (
    SELECT (at AT TIME ZONE 'America/Sao_Paulo') AS brt,
           (at AT TIME ZONE 'America/New_York')  AS ny
  )
  SELECT CASE
    WHEN extract(isodow FROM brt) > 5 THEN 'Fim de semana'
    WHEN brt::time <  time '09:00' THEN 'Pré-abertura'
    WHEN brt::time <  time '10:00' THEN 'Abertura dos futuros: ajustes do dia anterior'
    WHEN ny::time  <  time '09:30' THEN 'À vista aberta (B3): WIN ganha direção'
    WHEN ny::time  <  time '11:00' THEN 'Nova York aberta: maior volume e tendência'
    WHEN brt::time <  time '17:00' THEN 'Meio/fim do pregão à vista'
    WHEN brt::time <  time '18:30' THEN 'After/fechamento dos futuros'
    ELSE 'Mercado fechado'
  END FROM t
$$;

-- Correlação móvel dos log-retornos de dois ativos no mesmo tempo gráfico.
-- Pares de candles só entram quando os dois ativos têm o candle anterior e o
-- atual (sem atravessar buracos ou a noite).
CREATE OR REPLACE FUNCTION trbot_rolling_corr(
  sym_a text, sym_b text, tf text, t_from timestamptz, t_to timestamptz, win integer DEFAULT 30
) RETURNS TABLE (ts timestamptz, corr double precision) LANGUAGE sql STABLE AS $$
  WITH r AS (
    SELECT c.symbol, c.ts,
           ln(c.close / lag(c.close) OVER w) AS ret,
           c.ts - lag(c.ts) OVER w           AS gap
    FROM candles c
    WHERE c.timeframe = tf AND c.symbol IN (sym_a, sym_b)
      AND c.ts >= t_from - INTERVAL '3 days' AND c.ts < t_to AND c.close > 0
    WINDOW w AS (PARTITION BY c.symbol ORDER BY c.ts)
  ), j AS (
    SELECT a.ts, a.ret AS x, b.ret AS y
    FROM r a JOIN r b ON a.ts = b.ts AND a.gap = b.gap
    WHERE a.symbol = sym_a AND b.symbol = sym_b
      AND a.ret IS NOT NULL AND b.ret IS NOT NULL
      AND a.gap <= CASE tf WHEN 'M1' THEN INTERVAL '1 minute' WHEN 'M5' THEN INTERVAL '5 minutes'
                           WHEN 'M15' THEN INTERVAL '15 minutes' ELSE INTERVAL '1 hour' END
  ), k AS (
    SELECT j.ts,
           corr(j.x, j.y) OVER (ORDER BY j.ts ROWS BETWEEN win - 1 PRECEDING AND CURRENT ROW) AS corr,
           count(*)       OVER (ORDER BY j.ts ROWS BETWEEN win - 1 PRECEDING AND CURRENT ROW) AS n
    FROM j
  )
  SELECT k.ts, k.corr FROM k WHERE k.n = win AND k.ts >= t_from ORDER BY k.ts
$$;
