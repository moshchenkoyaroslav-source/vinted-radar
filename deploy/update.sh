#!/usr/bin/env bash
# Обновление вручную: git pull + зависимости + перезапуск.
# Как и /update, запоминает прежнюю версию: если новая не запустится, guard.sh вернёт её.
set -euo pipefail
cd "$(dirname "$0")/.."
OLD="$(git rev-parse HEAD)"
git pull --ff-only
NEW="$(git rev-parse HEAD)"
.venv/bin/pip install -r requirements.txt >/dev/null
.venv/bin/python -m vinted_radar backup >/dev/null || true
if [ "$OLD" != "$NEW" ]; then
  mkdir -p data
  printf '{"from": "%s", "to": "%s", "ts": %s}\n' "$OLD" "${NEW:0:7}" "$(date +%s)" > data/update_pending.json
  rm -f data/update_attempts
fi
sudo systemctl restart vinted-radar
echo "Обновлено. Логи: journalctl -u vinted-radar -f"
