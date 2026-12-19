# Чтение данных Яндекса

Команды ниже выполняются из каталога скилла. Подставьте адреса, номера и даты своего проекта. Все значения в примерах вымышлены. Запуск без `--live` требует `--input` и обходится без сети и ключей.

## Доступ

| Команды | Что передать процессу Python | Что проверить |
| --- | --- | --- |
| `sites`, `webmaster` | `YANDEX_WEBMASTER_TOKEN` | Отдельный [OAuth-токен Вебмастера](https://yandex.ru/dev/webmaster/doc/ru/tasks/how-to-get-oauth) для пользователя с уже подтверждёнными правами на сайт |
| `counters`, `goals`, `metrika` | `YANDEX_METRIKA_TOKEN` | Отдельный [OAuth-токен Метрики](https://yandex.ru/dev/metrika/ru/intro/quick-start) с доступом `metrika:read` к нужному счётчику |
| `wordstat` | [Системное хранилище](wordstat-access.md) либо `YANDEX_SEARCH_API_KEY` и `YANDEX_FOLDER_ID` | [Ключ Yandex Search API и ID каталога](https://aistudio.yandex.ru/ru/docs/search-api/operations/wordstat-gettop). Роль сервисного аккаунта `search-api.webSearch.user`, область действия ключа `yc.search-api.execute` |

Задавайте только нужные переменные окружения, без префиксов `OAuth` и `Api-Key`. Скрипт сам формирует заголовок для соответствующего сервиса. Не передавайте ключи в аргументах команд, сообщениях, файлах проекта и журналах. Скрипт не выдаёт права, не подтверждает сайты, не меняет счётчики или цели. Объём прав самих учётных данных определяет их владелец. В инструкции Яндекса по созданию приложения Вебмастера указаны `webmaster:hostinfo` и `webmaster:verify`. Скрипт использует только методы чтения.

## Выбор ресурса

Пропустите перечисление сайтов или счётчиков, если идентификаторы уже известны. Списки могут содержать другие проекты. При нескольких совпадениях уточните выбор, не выбирайте первый по порядку.

```sh
python scripts/yandex.py sites --live
python scripts/yandex.py counters --live
python scripts/yandex.py goals --live --counter-id 123
```

- `sites` получает [ID пользователя](https://yandex.ru/dev/webmaster/doc/ru/reference/user) и [список сайтов](https://yandex.ru/dev/webmaster/doc/ru/reference/hosts). Нужен `host_id` с точными схемой, доменом и портом, а также `verified: true`.
- `counters` читает [список счётчиков](https://yandex.ru/dev/metrika/ru/management/openapi/counter/counters). Начальная позиция `--offset 1`, размер страницы `--limit 1000`, максимум 10 000. Основной домен в `site` не доказывает, что счётчик работает только там.
- `goals` читает [список целей](https://yandex.ru/dev/metrika/ru/management/openapi/goal/goals). Для простых целей сверьте `id`, `name`, `type`, `status` и доступные `conditions`. Для составной цели проверьте отдельно шаги и условия. Одного названия для подтверждения результата недостаточно.

## Вебмастер

```sh
python scripts/yandex.py webmaster --live --host-id https:studio.example:443 --group url
python scripts/yandex.py webmaster --live --host-id https:studio.example:443 --group query --region 213 --device desktop
```

[Мониторинг поисковых запросов](https://yandex.ru/dev/webmaster/doc/ru/reference/host-query-analytics) читает органическую выдачу `WEB_LOCATION` методом POST. Группировка по умолчанию `query`. Доступны устройства `all`, `desktop`, `mobile` и `tablet`. Без региона и фильтра устройств берётся общий срез. Чтобы сопоставить страницы и фразы, задайте одинаковые настройки. Произвольные даты этим запросом не задаются. Проверьте дни в ответе.

Выдаётся одна страница, `--offset 0` и `--limit 50` по умолчанию, максимум 500 строк. При `partial: true` нельзя считать отсутствующий URL страницей без показов. Исходный `CTR` передаётся в процентах. Если его нет, скрипт рассчитывает его по кликам и ненулевому числу показов за день.

## Метрика

```sh
python scripts/yandex.py metrika --live --counter-id 123 --date-from 2026-03-10 --date-to 2026-03-11 --goal-id 25
```

В [табличном отчёте](https://yandex.ru/dev/metrika/ru/stat/openapi/data_1) задаются обе даты включительно. Скрипт запрашивает `accuracy=full` и фильтр [органического поиска](https://yandex.ru/dev/metrika/ru/stat/examples) `ym:s:lastTrafficSource=='organic'` для всех поисковых систем. [Группировки](https://yandex.ru/dev/metrika/ru/stat/attrandmetr/dim_all) — `ym:s:startURLDomain`, `ym:s:startURLPath` без параметров запроса и `ym:s:lastSearchEngineRoot`. Модель `last` соответствует [последнему переходу](https://yandex.ru/dev/metrika/ru/stat/param).

Без `--goal-id` запрашиваются только визиты. С ним добавляются визиты, в которых выполнена указанная цель. Например, `ym:s:goal25visits` учитывает визит один раз, даже если цель № 25 сработала дважды. При нуле визитов конверсия равна `null`. Проверьте [долю данных](https://yandex.ru/dev/metrika/ru/stat/sampling), даже если запрошена полная точность. Параметры страницы по умолчанию `--offset 1` и `--limit 100`, максимум 100 000 строк. В соседних страницах итог `totals` может повторяться, не складывайте его.

## Вордстат

Для списка фраз используйте [массовый сбор и сезонность](wordstat.md). Для обоих способов подходит один [мастер подключения](wordstat-access.md). Ниже описан прежний одиночный запрос. Пакетный бюджет на него не распространяется.

Используется [GetTop](https://aistudio.yandex.ru/ru/docs/search-api/api-ref/Wordstat/getTop) из Yandex Search API. Один запуск с двумя флагами разрешает одну попытку платного POST. До запуска согласуйте фразу, регион, устройства и расход по [действующему тарифу](https://aistudio.yandex.ru/ru/docs/search-api/pricing). Ввод примера ниже с действующим ключом может привести к списанию.

```sh
python scripts/yandex.py wordstat --live --allow-paid --phrase "мастер класс на гончарном круге" --region 213 --device all --limit 50 --raw
```

Максимум 400 символов в фразе. Доступны устройства `all`, `desktop`, `phone` и `tablet`. Без региона запрос охватывает все регионы. По умолчанию запрашивается 50 фраз, допустимо от 1 до 2000. Запишите дату получения и настройки отдельно. [Окно спроса](https://aistudio.yandex.ru/ru/docs/search-api/concepts/wordstat) не зависит от дат отчёта Метрики.

## Сохранение и повторный разбор

У команд `webmaster`, `metrika` и `wordstat` опция `--raw` печатает исходный JSON отчёта вместо разбора. Сохраните вывод в UTF-8 вне репозитория в новый файл. Проверьте успешный код выхода. Для повторного анализа передайте `--input` без параметров сети. Пример для оболочки с перенаправлением в UTF-8 из каталога скилла, когда уже есть разрешение на чтение счётчика и закрытый каталог `/private/reports`.

```sh
python scripts/yandex.py metrika --live --counter-id 123 --date-from 2026-03-10 --date-to 2026-03-11 --raw > /private/reports/visits.json
python scripts/yandex.py metrika --input /private/reports/visits.json
```

Все шесть команд принимают сохранённый ответ соответствующего метода. Вывод обычного разбора, CSV из интерфейса и снимок экрана имеют другой формат. В исходном ответе могут отсутствовать настройки запроса. Для воспроизводимости отдельно укажите источник, время, идентификатор ресурса, фильтры, смещение и лимит без секретов.

При HTTP 401 или 403 проверьте доступ к ресурсу и назначение токена. При 429 уточните квоту. Скрипт не переходит по перенаправлениям и не повторяет запросы. Если ответ на GetTop потерян, факт списания по ошибке подключения установить нельзя.
