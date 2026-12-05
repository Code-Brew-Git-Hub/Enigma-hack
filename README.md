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
Для `self / diagnose_internet` адаптер читает снимок абонента из той же сессии,
затем сервер вычисляет результат через `diagnose_internet()`. Для `clarify`
сервер возвращает вопрос маршрутизатора. Остальные маршруты пока не запускают
чтения или внешние действия.

Данные биллинга синтетические. По умолчанию разбор проходит через
`route_text()` с локальной HTTP-заглушкой модели для нескольких тестовых фраз.
Для обращения к настроенному OpenAI-совместимому API перед запуском задайте
в окружении `MODEL_BASE_URL` (базовый URL API), `MODEL_NAME` и при необходимости
`MODEL_API_KEY`. Имена указаны в `.env.example`. В строке журнала чтения
`routing=mock` отмечает заглушку, `routing=configured` — настроенное подключение.
Токен абонента передаётся только в API нашего сервера.

### Вычисляемая диагностика КТ-02

Отправьте `{"text":"Не работает интернет"}` на тот же `POST /api/chat`.
Выбор снимка зависит от тестовой сессии.

| Тестовый заголовок | Результат |
|---|---|
| `Authorization: Bearer demo-diag-status-3` | Абонплата не списалась, причина 3, `top_up_kopecks: 5001` и инструкция про авиарежим. |
| `Authorization: Bearer demo-diag-balance-310` | В снимке изменился только баланс, с 30000 до 31000 копеек. Причина 3, `top_up_kopecks: 4001`. |
| `Authorization: Bearer demo-diag-status-null` | Причина пока не определена, `reason: null`, `top_up_kopecks: null` и объяснение про неизвестный статус. |

Шумная реплика «Привет, инет с утра не грузит!» проходит тот же маршрут.
Сервер возвращает `accepted`, `progress` и `result` с `mode: "simulator"`.
Поле `diagnosis` содержит `reason`, `checked_facts`, `top_up_kopecks`,
`next_step` и `missing_fact` из `DiagnosisResult`, включая явные `null`.
`turn_id` остаётся на уровне события. В `cards` по-прежнему приходит карточка
`type: "diagnosis"` с готовыми `title` и `next_step_text`. При
`top_up_kopecks: null` сумму и кнопку пополнения скрываем. `decision: "handoff"`
указывает маршрут и не означает, что запрос уже передан оператору.

Результат вычисляется по снимку учебной сессии. По `turn_id` ищите
`event=billing_snapshot_read` и `event=diagnosis_calculated` в журнале Uvicorn.
Для штатного прогона КТ-02 оставьте переменные модели пустыми, чтобы
использовать локальную заглушку. Ни оплата, ни передача, ни SMS в этом
сценарии не вызываются.

Проверки: `python -m pytest backend/tests`.

### Чтение живого стенда

Для запуска того же API с профилем стенда в PowerShell:

```powershell
$env:BILLING_MODE='stand'
python -m uvicorn app.main:app --app-dir backend --host 127.0.0.1 --port 8000
```

В Authorization передавайте Bearer-токен учебного абонента, выданный стендом.
Демонстрационные токены в этом режиме не принимаются. Сервер вызывает только
GET /profile и использует результат для баланса и правил диагностики. Ошибка
стенда не подменяется имитатором. Модель остаётся mock, пока не настроена отдельно.
Статус проверки токена получается до открытия NDJSON-потока.

Проверка восьми учебных профилей без операций:

```powershell
python backend/scripts/verify_stand_readonly.py --all-eight --output ../Temp/stand-readonly-verification.json
```

Командные MOTIV_CLIENT_ID и MOTIV_CLIENT_SECRET задаются в локальном `.env`,
исключённом из Git. Скрипт выполняет только POST /oauth/token и GET /profile.
Он не читает SMS, не вызывает изменения услуг, платёжные методы, handoff или reset.
Подробности преобразования полей и ограничения — [docs/stand-access.md](docs/stand-access.md).
