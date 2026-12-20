#!/bin/bash
# Sobe o X virtual, instala o terminal MT5 na primeira execução (fica no volume)
# e inicia a ponte. O pacote MetaTrader5 abre o terminal sozinho via MT5_PATH.
set -euo pipefail

MT5_SETUP_URL="${MT5_SETUP_URL:-https://download.mql5.com/cdn/web/metaquotes.software.corp/mt5/mt5setup.exe}"
MT5_DIR="$WINEPREFIX/drive_c/Program Files/MetaTrader 5"

rm -f /tmp/.X99-lock
Xvfb :99 -screen 0 1280x800x24 -nolisten tcp &
sleep 2

# VNC só se pedido (para login manual ou depuração). Não publique a porta 5900.
if [[ -n "${VNC_PASSWORD:-}" ]]; then
  x11vnc -display :99 -forever -shared -quiet -passwd "$VNC_PASSWORD" -rfbport 5900 &
fi

if [[ ! -f "$MT5_DIR/terminal64.exe" ]]; then
  echo "Instalando MetaTrader 5 em $MT5_DIR ..."
  curl -fsSL -o /tmp/mt5setup.exe "$MT5_SETUP_URL"
  wine /tmp/mt5setup.exe /auto || true
  for _ in $(seq 1 120); do
    [[ -f "$MT5_DIR/terminal64.exe" ]] && break
    sleep 5
  done
  wineserver -k || true
  rm -f /tmp/mt5setup.exe
  [[ -f "$MT5_DIR/terminal64.exe" ]] || { echo "Falha ao instalar o MT5"; exit 1; }
fi

export MT5_PATH='C:\Program Files\MetaTrader 5\terminal64.exe'
exec wine "$PYWIN" 'Z:\home\mt5\bridge\bridge.py' 2>&1
