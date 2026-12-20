# Ponte MT5 sob Wine: terminal MetaTrader 5 + Python do Windows + bridge.py.
# Imagem pesada (~2 GB). Roda como serviço separado do compose principal.
FROM ubuntu:24.04

ENV DEBIAN_FRONTEND=noninteractive \
    WINEARCH=win64 \
    WINEDEBUG=-all \
    WINEPREFIX=/home/mt5/.wine \
    # sem diálogos de instalação do Wine Mono/Gecko (travariam o build sem tela)
    WINEDLLOVERRIDES="mscoree,mshtml=" \
    DISPLAY=:99 \
    PYTHONIOENCODING=utf-8

# Wine 9 dos repositórios do Ubuntu (sem depender do repositório da WineHQ)
RUN dpkg --add-architecture i386 \
 && apt-get update \
 && apt-get install -y --no-install-recommends \
      ca-certificates curl unzip xvfb xauth x11vnc procps \
      wine wine64 wine32:i386 \
 && rm -rf /var/lib/apt/lists/*

RUN useradd --create-home --uid 10001 mt5
USER mt5
WORKDIR /home/mt5

# Python do Windows sem instalador: o pacote oficial "python" do NuGet traz o
# Python completo (com pip) numa pasta. Basta descompactar dentro do Wine,
# o que evita o instalador .exe, que não funciona bem sem tela.
# numpy<2: o numpy 2 chama funções do ucrtbase que o Wine 9 ainda não tem.
ARG PYTHON_WIN_VERSION=3.11.9
ENV PYWIN="C:\\Python\\python.exe"
RUN wineboot --init \
 && wineserver -w \
 && curl -fsSL -o /tmp/python.nupkg \
      "https://api.nuget.org/v3-flatcontainer/python/${PYTHON_WIN_VERSION}/python.${PYTHON_WIN_VERSION}.nupkg" \
 && unzip -q /tmp/python.nupkg 'tools/*' -d /tmp/python \
 && mkdir -p "$WINEPREFIX/drive_c/Python" \
 && cp -r /tmp/python/tools/. "$WINEPREFIX/drive_c/Python/" \
 && rm -rf /tmp/python /tmp/python.nupkg \
 && wine "$PYWIN" -m pip install --no-cache-dir --no-warn-script-location "numpy<2" MetaTrader5 \
 && wine "$PYWIN" -c "import MetaTrader5, numpy; print('MetaTrader5', MetaTrader5.__version__)" \
 && wineserver -w

COPY --chown=mt5:mt5 app/bridge.py /home/mt5/bridge/bridge.py
COPY --chown=mt5:mt5 entrypoint.sh /home/mt5/entrypoint.sh

EXPOSE 8765
HEALTHCHECK --interval=30s --timeout=10s --start-period=300s --retries=3 \
  CMD curl -fsS http://127.0.0.1:8765/health || exit 1

ENTRYPOINT ["/bin/bash", "/home/mt5/entrypoint.sh"]
