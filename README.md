# vinted-radar

Бот для отслеживания объявлений на Vinted. Сейчас: только проверка доступа.

## Запуск проверки

```bash
python3 -m venv venv
source venv/bin/activate      # Windows: venv\Scripts\activate
pip install -r requirements.txt
python check_access.py "nike"
python check_access.py "carhartt jacket" --max-price 60
```

Скрипт печатает статус ответов Vinted и первые объявления.
Запускать с домашнего интернета (без VPN), лучше из Германии.
