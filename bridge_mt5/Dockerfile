# Ponte MT5 sob Wine: terminal MetaTrader 5 + Python do Windows + bridge.py.
# Imagem pesada (~2 GB). Roda como serviço separado do compose principal.
FROM debian:bookworm-slim

ENV DEBIAN_FRONTEND=noninteractive \
    WINEARCH=win64 \
    WINEDEBUG=-all \
    WINEPREFIX=/home/mt5/.wine \
    DISPLAY=:99

RUN dpkg --add-architecture i386 \
 && apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates curl gnupg xvfb xauth x11vnc procps \
 && mkdir -pm755 /etc/apt/keyrings \
 && curl -fsSL https://dl.winehq.org/wine-builds/winehq.key | gpg --dearmor -o /etc/apt/keyrings/winehq-archive.key \
 && curl -fsSL -o /etc/apt/sources.list.d/winehq-bookworm.sources \
      https://dl.winehq.org/wine-builds/debian/dists/bookworm/winehq-bookworm.sources \
 && apt-get update \
 && apt-get install -y --install-recommends winehq-stable \
 && rm -rf /var/lib/apt/lists/*

RUN useradd --create-home --uid 10001 mt5
USER mt5
WORKDIR /home/mt5

# Python do Windows dentro do Wine + pacote oficial MetaTrader5
ARG PYTHON_WIN_VERSION=3.11.9
RUN curl -fsSL -o /tmp/python.exe \
      https://www.python.org/ftp/python/${PYTHON_WIN_VERSION}/python-${PYTHON_WIN_VERSION}-amd64.exe \
 && xvfb-run -a wineboot --init \
 && xvfb-run -a wine /tmp/python.exe /quiet InstallAllUsers=1 PrependPath=1 Include_test=0 Include_doc=0 \
 && wineserver -w \
 && wine python -m pip install --no-cache-dir MetaTrader5 \
 && wineserver -w \
 && rm /tmp/python.exe

COPY --chown=mt5:mt5 app/bridge.py /home/mt5/bridge/bridge.py
COPY --chown=mt5:mt5 entrypoint.sh /home/mt5/entrypoint.sh

EXPOSE 8765
HEALTHCHECK --interval=30s --timeout=10s --start-period=300s --retries=3 \
  CMD curl -fsS http://127.0.0.1:8765/health || exit 1

ENTRYPOINT ["/bin/bash", "/home/mt5/entrypoint.sh"]
