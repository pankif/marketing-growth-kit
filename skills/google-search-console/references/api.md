# Доступ к Search Console

## Подключение только для чтения

В проекте Google Cloud включи Search Console API. Владелец ресурса должен разрешить доступ учётной записи, от которой получен токен. Используй свой уже доверенный [процесс OAuth 2.0](https://developers.google.com/webmaster-tools/v1/how-tos/authorizing) с областью `https://www.googleapis.com/auth/webmasters.readonly`. Для текущего процесса передай короткоживущий **access token** через `GSC_ACCESS_TOKEN`. Не клади его в файл проекта, командную строку, отчёт или переписку. Наличие токена не означает разрешение на запрос.

Утилита не запрашивает и не обновляет токены, не проверяет выданные области доступа и вызывает только три метода чтения. Без `--live` сеть не используется. При `--live` один запуск делает один запрос по HTTPS, без повторов и переходов по редиректам. При 401 проверь срок токена, при 403 права, ресурс и настройки API, при 429 лимиты. Ошибка или отсутствие доступа не означает отсутствие трафика.

Примеры с вымышленным сайтом даны из каталога скилла. Подставь свои значения. Для каждого запуска выбери один источник, `--input` либо `--live`.

```sh
python scripts/gsc.py sites --live
python scripts/gsc.py search --live --site sc-domain:studio.example --date-from 2026-07-01 --date-to 2026-07-07 --scope overall --dimensions total
python scripts/gsc.py search --live --site sc-domain:studio.example --date-from 2026-07-01 --date-to 2026-07-07 --scope overall --dimensions query page --limit 500
python scripts/gsc.py search --live --site sc-domain:studio.example --date-from 2026-07-01 --date-to 2026-07-07 --scope generativeAi --dimensions page
python scripts/gsc.py inspect --live --site https://studio.example/ --url https://studio.example/workshops/wheel
```

`--raw` доступен при `--live` для вывода исходного JSON. Сохрани его в закрытом месте в UTF-8 и запиши параметры отдельно. При повторном разборе замени `--live --raw` на `--input путь-к-файлу`, оставь остальные параметры. Для локального файла сайт, даты, предел и смещение служат описанием исходного запроса. Они не фильтруют уже полученные данные. Нормализованный JSON и CSV из интерфейса не являются исходным ответом метода. Результат выводится в stdout. Ошибки имеют код 2 и пояснение в stderr.

Если в сохранённых строках есть `page` и задан `--site`, скрипт проверяет принадлежность URL ресурсу. Для `date` и заданной пары дат он сверяет попадание в интервал. Несовпадение останавливает разбор, строки не отбрасываются выборочно. Для итогов без этих измерений сверить параметры по ответу невозможно. Для URL Inspection переданный адрес берётся из вашей команды, поэтому сохраняйте его вместе с исходным ответом.

## Методы

- [Sites.list](https://developers.google.com/webmaster-tools/v1/sites/list) возвращает доступные ресурсы и права. Копируй точный `siteUrl`. Для префикса нужен завершающий слеш. В примерах доменный ресурс включает поддомены.
- [Search Analytics.query](https://developers.google.com/webmaster-tools/v1/searchanalytics/query) читает окончательные данные за включительный интервал по тихоокеанскому времени США. В онлайн-режиме требуется пара дат. Поддерживаются `--type web` по умолчанию, `webMultimodal` и `discover`. Укажи явно `--scope overall` или `--scope generativeAi` и `--dimensions`. Для итога без группировки используется только `total`. Другие варианты — `date`, `country`, `device`, `page` в нужном порядке. В обычном `web` дополнительно доступны `query` и `brandedClassification`. У Google классификация брендовых запросов зависит от ресурса, периода и объёма данных.
- [Generative AI в Search Analytics](https://developers.google.com/search/blog/2026/12/search-console-api-ai-platforms) доступен с 18 мая 2026 года. В [ИИ-отчёте поиска](https://support.google.com/webmasters/answer/16984139) AI Overviews и AI Mode учитываются совместно. Скрипт не принимает фразы для ИИ и не заполняет позиции у ИИ или Discover.
- [URL Inspection.index.inspect](https://developers.google.com/webmaster-tools/v1/urlInspection.index/inspect) запрашивает один URL выбранного ресурса. Диагностируй статус по [полям indexStatusResult](https://developers.google.com/webmaster-tools/v1/urlInspection.index/UrlInspectionResult). Отправки на переобход нет.

## Предупреждения

| Код | Как трактовать |
| --- | --- |
| `top_rows_only` | API может вернуть только верхние строки. Редкие запросы скрываются. Полнота не гарантирована даже при переборе всех смещений |
| `row_limit`, `offset` | Достигнут указанный размер страницы или пропущено начало. Для следующей порции пользователь может отдельно запросить `--offset`. Онлайн по умолчанию 0 и `--limit 1000`, размер допускается от 1 до 25 000 |
| `no_rows`, `incomplete` | Нет строк или есть метаданные неполного периода. Не заполняй пропуски нулями |
| `included_in_overall` | Не прибавляй ИИ-часть повторно к общему отчёту |
| `indexed_version_only`, `no_index_data` | Данные известной Google версии или отсутствие вердикта. Требуется отдельная проверка текущей страницы |
