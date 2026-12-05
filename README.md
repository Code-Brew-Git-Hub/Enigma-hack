# EnigmaHack

## Локальная стыковка WebView и сервера

Нужен Python 3.11 или новее. Из корня репозитория активируйте локальное
виртуальное окружение и выполните:

```sh
python -m pip install -e "./backend[test]"
python -m uvicorn app.main:app --app-dir backend --host 127.0.0.1 --port 8000
```

Для запроса используйте `POST http://127.0.0.1:8000/api/chat` с
`Content-Type: application/json` и телом `{"text":"скока денег осталось"}`.
Отдельно запущенный фронт может проксировать `/api` на этот адрес.

| Тестовый заголовок | Результат |
|---|---|
| `Authorization: Bearer demo-a` | `0` копеек |
| `Authorization: Bearer demo-b` | `30000` копеек |
| `Authorization: Bearer demo-missing` | `null`, значение недоступно |
| Без заголовка или с неизвестным токеном | HTTP 401 с JSON до открытия потока |

Успешное чтение отдаёт NDJSON с событиями `accepted`, `progress` и `result`.
Каждое событие содержит общий `turn_id` и номер `seq`. По `turn_id` можно найти
запись чтения в журнале Uvicorn. Токены и текст обращения в запись не входят.

Этот сервер использует синтетические данные и временный разбор нескольких
тестовых фраз. Интеграции с моделью и стендом Мотива пока нет.

Проверки: `python -m pytest backend/tests/integration`.
