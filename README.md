# vinted-radar

Личный бот для Vinted: следит за брендами и вещами, находит выгодные
объявления и шлёт их в Telegram. Работает на Raspberry Pi.

План разработки: [docs/PLAN.md](docs/PLAN.md).

## Сейчас в репозитории (этап проверки)

| Скрипт | Что делает |
|---|---|
| `check_access.py` | Один поиск, печатает объявления |
| `diagnose.py` | Полная проверка: фильтры, страницы, лайки, стабильность |
| `capture.py` | Проверяет новый JSON API и сохраняет образцы ответов в `fixtures.zip` |

```bash
pip install -r requirements.txt
python capture.py
```

Запускать с домашнего интернета (без VPN). На Windows перед запуском:
`$env:PYTHONUTF8=1`.
