#!/usr/bin/env bash
# Установка vinted-radar на Raspberry Pi (Raspberry Pi OS 64-bit) или любой Linux с systemd.
#   bash deploy/install.sh
set -euo pipefail
cd "$(dirname "$0")/.."
DIR="$(pwd)"
USER_NAME="$(id -un)"

echo "==> Папка: $DIR, пользователь: $USER_NAME"
ARCH="$(uname -m)"
if [ "$ARCH" != "aarch64" ] && [ "$ARCH" != "x86_64" ]; then
  echo "!! Архитектура $ARCH. Для curl_cffi нужна 64-битная система (aarch64)."
  echo "   Установите Raspberry Pi OS (64-bit) и повторите."
  exit 1
fi

if ! python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)'; then
  echo "!! Нужен Python 3.11+ (у вас $(python3 --version))."
  exit 1
fi

if ! python3 -c 'import venv, ensurepip' 2>/dev/null; then
  echo "==> Ставлю python3-venv (нужен sudo)"
  sudo apt-get update && sudo apt-get install -y python3-venv
fi

echo "==> Виртуальное окружение и зависимости (на Pi займёт пару минут)"
python3 -m venv .venv
.venv/bin/pip install --upgrade pip >/dev/null
.venv/bin/pip install -r requirements.txt

mkdir -p data
if [ ! -f .env ]; then
  cp .env.example .env
  echo "==> Создан .env — впишите TELEGRAM_TOKEN: nano $DIR/.env"
fi

echo "==> Проверка доступа к Vinted"
.venv/bin/python -m vinted_radar diagnose || true

echo "==> Сервис systemd"
sed -e "s#__USER__#$USER_NAME#g" -e "s#__DIR__#$DIR#g" deploy/vinted-radar.service \
  | sudo tee /etc/systemd/system/vinted-radar.service >/dev/null
sudo systemctl daemon-reload
sudo systemctl enable vinted-radar >/dev/null

sudo systemctl restart vinted-radar
echo "==> Запущено. Логи: journalctl -u vinted-radar -f"
if ! grep -q '^TELEGRAM_TOKEN=.\+' .env; then
  echo "!! TELEGRAM_TOKEN не задан: веб-интерфейс работает, но уведомлений не будет."
  echo "   Впишите токен (nano $DIR/.env) и выполните: sudo systemctl restart vinted-radar"
fi
.venv/bin/python -m vinted_radar info
IP="$(hostname -I 2>/dev/null | awk '{print $1}')"
echo "==> Веб-интерфейс: http://${IP:-raspberrypi.local}:$(grep -E '^WEB_PORT=' .env | cut -d= -f2 || echo 8000)"
