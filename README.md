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

Сервер проверяет сессию до вызова `route_text()`. Если маршрут
`self / read_balance`, адаптер читает баланс абонента из проверенной сессии.
Для `clarify` сервер возвращает вопрос маршрутизатора. Остальные маршруты
пока не запускают чтения или внешние действия.

Данные биллинга синтетические. По умолчанию разбор проходит через
`route_text()` с локальной HTTP-заглушкой модели для нескольких тестовых фраз.
Для обращения к настроенному OpenAI-совместимому API перед запуском задайте
в окружении `MODEL_BASE_URL` (базовый URL API), `MODEL_NAME` и при необходимости
`MODEL_API_KEY`. Имена указаны в `.env.example`. В строке журнала чтения
`routing=mock` отмечает заглушку, `routing=configured` — настроенное подключение.
Токен абонента передаётся только в API нашего сервера.

### Предпросмотр диагностики в WebView

Отправьте `{"text":"Не работает интернет"}` на тот же `POST /api/chat`.
Выбор снимка зависит от тестовой сессии.

| Тестовый заголовок | Результат |
|---|---|
| `Authorization: Bearer demo-diag-status-3` | Абонплата не списалась, причина 3, `top_up_kopecks: 5001` и инструкция про авиарежим. |
| `Authorization: Bearer demo-diag-status-null` | Причина пока не определена, `reason: null`, `top_up_kopecks: null` и объяснение про неизвестный статус. |

После `accepted` сервер возвращает `result` с `mode: "diagnosis_preview"` и
полем `diagnosis`. Оно содержит `reason`, `checked_facts`, `top_up_kopecks`,
`next_step` и `missing_fact` из `DiagnosisResult`, включая явные `null`.
`turn_id` остаётся на уровне события. В `cards` по-прежнему приходит карточка
`type: "diagnosis"` с готовыми `title` и `next_step_text`. При
`top_up_kopecks: null` сумму и кнопку пополнения скрываем. `decision: "handoff"`
указывает маршрут и не означает, что запрос уже передан оператору.

Ответы подготовлены заранее для проверки экрана. По `turn_id` ищите
`event=diagnosis_preview` в журнале Uvicorn. Этот режим не вызывает правила
диагностики или операции оплаты и передачи.

Проверки: `python -m pytest backend/tests/integration`.
