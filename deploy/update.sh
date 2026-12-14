#!/usr/bin/env bash
# Обновление: git pull + зависимости + перезапуск.
set -euo pipefail
cd "$(dirname "$0")/.."
git pull --ff-only
.venv/bin/pip install -r requirements.txt >/dev/null
.venv/bin/python -m vinted_radar backup >/dev/null || true
sudo systemctl restart vinted-radar
echo "Обновлено. Логи: journalctl -u vinted-radar -f"
