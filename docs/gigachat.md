# Подключение GigaChat

Выбран `GigaChat-3-Ultra` — идентификатор Ultra 3.5 из кабинета.
Модель разбирает текст в существующие четыре intent; баланс и причины проблем
вычисляет сервер по проверенному профилю. Модель не выполняет операции биллинга.
Это подключение не реализует остальные сценарии кейса автоматически.

## Настройки

В корневом `.env`, исключённом из Git, либо в переменных окружения:

```dotenv
MODEL_PROVIDER=gigachat
GIGACHAT_CREDENTIALS=<Authorization Key>
GIGACHAT_SCOPE=GIGACHAT_API_PERS
GIGACHAT_MODEL=GigaChat-3-Ultra
GIGACHAT_STRUCTURED=1
GIGACHAT_TIMEOUT_SECONDS=8
```

Окружение имеет приоритет над `.env`. Scope берётся из кабинета; поддерживаются
также `GIGACHAT_API_B2B` и `GIGACHAT_API_CORP`. Client ID отдельно не нужен.
Для имитатора явно задавайте `MODEL_PROVIDER=mock`; `auto` сохраняет прежний
выбор OpenAI-совместимого API через MODEL_BASE_URL/MODEL_NAME/MODEL_API_KEY.

OAuth использует фиксированный адрес
`https://ngw.devices.sberbank.ru:9443/api/v2/oauth`; inference —
`https://api.giga.chat/v1/chat/completions`. Токен кешируется до истечения срока,
после 401 обновляется один раз. После 429, 5xx и таймаута повторов нет.
Редиректы и cookies отключены. Учётные данные ограничены адресами GigaChat.
Структурированный JSON дополнительно проверяется Pydantic и правилами сервера;
обрезанный, отфильтрованный и некорректный ответ приводит к уточнению.

TLS проверяется всегда. Если цепочка требует российского корневого сертификата,
скачайте публичный PEM по ссылке из официальной инструкции и укажите
`GIGACHAT_CA_BUNDLE`. Относительный путь считается от корня репозитория.
Локально используется `../Temp/gigachat-russian-root.crt`; системное хранилище
сертификатов не изменяется. Сам файл и ключи в репозиторий не добавляются.

## Проверки

После установки backend с тестовыми зависимостями:

```sh
python -m pytest backend/tests -q
python backend/scripts/eval_gigachat.py --models-only
python backend/scripts/eval_gigachat.py --output ../Temp/gigachat-eval.json
python backend/scripts/verify_stand_readonly.py --provider gigachat --all-eight --output ../Temp/stand-gigachat-verification.json
```

Последние три команды обращаются к внешним API; eval расходует квоту модели.
Без `--provider gigachat` проверка стенда использует mock. На Мотиве разрешены
только `POST /oauth/token` и `GET /profile`. SMS, платежи, услуги, сброс и
передача оператору не вызываются.

5 декабря 2026: 96 серверных тестов прошли. Ultra прошла 14/14 синтетических
примеров (12 вызовов модели и два локальных ограничения), медиана разбора
836,5 мс, сумма total_tokens из API — 2880. Это набор для разработки промпта,
не независимая оценка качества и не полное покрытие кейса.
Протокол: `Temp/gigachat-ultra-routing-eval.json` вне репозитория.
Сквозная проверка FastAPI TestClient → GigaChat → живой профиль Мотива прошла
8/8 причин; суммы для причин 3 и 5 — 19301 и 6000 копеек. Проверены NDJSON,
одна карточка и события аудита по turn_id. Протокол:
`Temp/stand-gigachat-verification.json`. Это проверка API, браузерная приёмка
реальной модели в этот прогон не входит.
Число токенов не является оценкой стоимости: тарификация и кеширование
проверяются по кабинету аккаунта.

В модель не передаются профиль, токен абонента или командный пароль. Из текста
удаляются распознанные SMS-коды и секреты. В журнале сохраняются turn_id,
длительность и счётчики usage, без текста и ключей. Это ограниченный фильтр,
поэтому при проверках используйте синтетические обращения.

## Официальные источники

- [Авторизация и REST API](https://developers.sber.ru/docs/ru/gigachat/api/reference/rest/gigachat-api)
- [Структурированный вывод](https://developers.sber.ru/docs/ru/gigachat/guides/structured-output)
- [Модели](https://developers.sber.ru/docs/ru/gigachat/models/main)
- [Сертификаты](https://developers.sber.ru/docs/ru/gigachat/certificates)
