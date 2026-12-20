# Construído a partir da raiz do repositório (contexto "."), ver docker-compose.yml
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /app

COPY libs/core /src/libs/core
COPY services/collector_market /src/services/collector_market
RUN pip install /src/libs/core /src/services/collector_market

COPY config /app/config

RUN useradd --create-home --uid 10001 app
USER app

CMD ["collector-market", "run"]
