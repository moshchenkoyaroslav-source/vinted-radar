#!/usr/bin/env bash
# Защита от неудачного обновления. systemd запускает этот скрипт перед каждым стартом
# радара (ExecStartPre). Если после /update новая версия так и не проработала 90 секунд
# и systemd уже 3 раза её перезапускал — возвращаем прежнюю версию кода.
# Скрипт всегда завершается успешно, чтобы радар запустился в любом случае.
cd "$(dirname "$0")/.." || exit 0
P=data/update_pending.json
[ -f "$P" ] || exit 0

N=$(( $(cat data/update_attempts 2>/dev/null || echo 0) + 1 ))
echo "$N" > data/update_attempts
[ "$N" -le 3 ] && exit 0

FROM=$(sed -n 's/.*"from": *"\([0-9a-f]\{7,40\}\)".*/\1/p' "$P")
if [ -z "$FROM" ]; then
  rm -f "$P" data/update_attempts
  exit 0
fi
echo "vinted-radar: новая версия не запускается — возвращаю $FROM"
if git reset --keep "$FROM"; then
  .venv/bin/pip install -q -r requirements.txt || true
  mv "$P" data/update_rolled_back.json
else
  echo "vinted-radar: откат не удался (локальные правки?) — нужен ручной git reset"
  rm -f "$P"
fi
rm -f data/update_attempts
exit 0
