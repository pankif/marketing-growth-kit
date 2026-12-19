# Справочник Marketing Growth Kit

[Как начать с бизнес-задачи](../README.md) · [Локальные команды](#локальные-команды) · [Доступ к сервисам](#когда-нужен-доступ-к-сервисам)

Скилл — папка с инструкцией для агента. У некоторых скиллов есть программы для воспроизводимых расчётов. Можно обратиться к агенту за готовым выводом или запустить отдельную команду и получить данные в JSON.

## Как выбрать скилл

Для общей задачи используйте [`$growth-manager`](../skills/growth-manager/SKILL.md). Он выбирает проверки, сопоставляет результаты и предлагает, куда вложить ограниченное время. Для конкретного результата можно обратиться к одному из девяти профильных скиллов напрямую.

| Что нужно сделать | Скилл | Что подготовить |
| --- | --- | --- |
| Собрать описание продукта и цели | [`$project-setup`](../skills/project-setup/SKILL.md) | Условия предложения, аудиторию и доступные материалы |
| Найти препятствия на странице или сайте | [`$seo-audit`](../skills/seo-audit/SKILL.md) | Адрес и HTML, при наличии HTTP-ответы, карту сайта и отчёты скорости |
| Оценить спрос и сезонность, разобрать показы, визиты и цели Яндекса | [`$yandex-analytics`](../skills/yandex-analytics/SKILL.md) | Список фраз и бюджет или ответы Вордстата, Вебмастера, Метрики |
| Проверить видимость в Google и статус конкретного URL | [`$google-search-console`](../skills/google-search-console/SKILL.md) | Исходный ответ Search Console, ресурс, вид отчёта, даты и группировку |
| Узнать, кого советует ИИ и на кого ссылается | [`$geo-audit`](../skills/geo-audit/SKILL.md) | Задачи клиентов или сохранённые вопросы, ответы, источники и условия получения |
| Выбрать тему, обновить страницу или найти место для публикации | [`$seo-strategy`](../skills/seo-strategy/SKILL.md) | Потребности клиентов, страницы, поисковые запросы и доступные отчёты |
| Написать текст страницы или одного блока | [`$seo-content`](../skills/seo-content/SKILL.md) | Задачу читателя и доказательства обещаний |
| Проверить черновик до выпуска | [`$seo-content-review`](../skills/seo-content-review/SKILL.md) | Конкретную версию и первичные источники |
| Определить, можно ли связать визит с заявкой или оплатой | [`$conversion-measurement`](../skills/conversion-measurement/SKILL.md) | Смысл целевых действий, имеющиеся показатели и способ их связи |

Пример для рабочего проекта после подключения скиллов.

> Используй `$seo-content-review`. Проверь приложенный текст про тарифы по действующему прайсу. Где мы обещаем лишнее? Дай точные замены и перечисли вопросы, которые нужно закрыть до публикации.

## Локальные команды

Запускайте из корня репозитория. Все примеры ниже используют вымышленную [мастерскую](../examples/ceramics/README.md), работают без сети и ключей. Достаточно стандартной библиотеки Python 3.11+. Если интерпретатор у вас вызывается командой `python3`, замените первое слово. Для своих файлов используйте UTF-8. Инструкции внутри скиллов могут приводить пути от папки самого скилла.

### Проверить страницу и сайт

[`audit_html.py`](../skills/seo-audit/scripts/audit_html.py) принимает HTML и конечный адрес страницы для разбора относительных ссылок. [`audit_site.py`](../skills/seo-audit/scripts/audit_site.py) использует [список ответов](../examples/ceramics/site.json), локальные страницы и дополнительные отчёты. [Формат входных данных](../skills/seo-audit/references/site.md).

```sh
python skills/seo-audit/scripts/audit_html.py examples/ceramics/workshop.html --url https://studio.example/workshops/wheel
python skills/seo-audit/scripts/audit_site.py --input examples/ceramics/site.json --robots examples/ceramics/site/robots.txt --sitemap examples/ceramics/site/sitemap.xml --speed examples/ceramics/site/lab.json --speed examples/ceramics/site/field.json
```

В результате первой команды ищите `noindex:googlebot`. Во втором отчёте сверьте статус, редиректы и путь к странице. [Подробный разбор](../examples/ceramics/review.md) объясняет, как читать ограничения и замеры скорости.

<details>
<summary>Поля отчёта HTML и границы проверки</summary>

- `titles`, `descriptions`, `h1`, `canonicals` и `robots` сохраняют повторения. `language` берётся из `html lang`. Скрипт различает отсутствие значения, пустой тег и несколько тегов.
- `internal_links` содержит ссылки на другие адреса в пределах одной схемы, хоста и порта. Параметры запроса сохраняются, фрагменты удаляются. `other_hosts` считает ссылки на другие источники по имени хоста. `invalid_links` показывает число ссылок, которые не удалось разобрать.
- `json_ld_types` перечисляет типы верхнего уровня и `@graph`. Корректность словаря Schema.org и право на расширенное отображение не проверяются.
- `flags` указывает, что стоит перепроверить. Код выхода `0` означает успешный разбор, включая страницы с замечаниями. Ошибки чтения и неверные аргументы дают ненулевой код и сообщение в stderr.

Используется [HTMLParser](https://docs.python.org/3/library/html.parser.html). Результат может отличаться от DOM браузера, особенно при повреждённой разметке, динамических вставках и скрытых элементах. Убедитесь, что снимок содержит нужную страницу. По файлу нельзя определить HTTP-статус, фактическую индексацию, позиции, частоту рекомендаций в ответах ИИ или выручку.

</details>

### Разобрать ответы поисковых сервисов

[`gsc.py`](../skills/google-search-console/scripts/gsc.py) и [`yandex.py`](../skills/yandex-analytics/scripts/yandex.py) принимают через `--input` исходный JSON соответствующего метода API. Сохраняйте параметры отдельно, в ответах может не быть сайта, фильтров или группировки. Экспорт CSV из интерфейса и уже обработанный результат в этот аргумент не подходят.

```sh
python skills/google-search-console/scripts/gsc.py inspect --input examples/ceramics/google/inspection.json --url https://studio.example/workshops/wheel
python skills/google-search-console/scripts/gsc.py search --input examples/ceramics/google/web.json --site sc-domain:studio.example --date-from 2026-07-01 --date-to 2026-07-07 --scope overall --dimensions page
python skills/google-search-console/scripts/gsc.py search --input examples/ceramics/google/ai.json --site sc-domain:studio.example --date-from 2026-07-01 --date-to 2026-07-07 --scope generativeAi --dimensions page
python skills/yandex-analytics/scripts/yandex.py webmaster --input examples/ceramics/yandex/webmaster.json
python skills/yandex-analytics/scripts/yandex.py metrika --input examples/ceramics/yandex/metrika.json
python skills/yandex-analytics/scripts/yandex.py wordstat --input examples/ceramics/yandex/wordstat.json
```

- [В примере Google](../examples/ceramics/review.md) из 35 кликов 4 пришлись на ИИ-часть. Они уже учтены в общем итоге. Состояние индекса зафиксировано позже.
- [В примере Яндекса](../examples/ceramics/yandex/README.md) в 3 из 20 визитов на страницу занятия сработала цель «клик по расписанию». Получилось 15%. Оплаты по этому отчёту неизвестны.

### Подобрать фразы и оценить сезонность

[`wordstat.py`](../skills/yandex-analytics/scripts/wordstat.py) готовит смету `plan` по файлу UTF-8 и объединяет результаты через `report`. В обоих случаях Яндекс не вызывается.

```sh
python skills/yandex-analytics/scripts/wordstat.py plan examples/ceramics/yandex/wordstat-batch/phrases.txt --years 2 --budget-rub 0.10
python skills/yandex-analytics/scripts/wordstat.py report examples/ceramics/yandex/wordstat-batch
```

В [учебном разборе](../examples/ceramics/yandex/README.md#список-фраз-и-сезонность) две фразы с историей стоят по смете 0,08 ₽. Из сохранённых ответов получаются десять уникальных фраз. Смысловые группы формирует агент. [Бюджет, платный запуск, сохранение и пересчёт](../skills/yandex-analytics/references/wordstat.md).

### Сравнить два периода поиска

[`compare_search.py`](../skills/seo-strategy/scripts/compare_search.py) принимает два **результата обработки** одного сервиса — `gsc.py search` либо `yandex.py webmaster`. Ниже они уже готовы. Для своих данных передавайте `--same-segment` только после [проверки сопоставимости](../skills/seo-strategy/references/compare.md).

```sh
python skills/seo-strategy/scripts/compare_search.py --previous examples/ceramics/google/before.json --current examples/ceramics/google/after.json --same-segment
python skills/seo-strategy/scripts/compare_search.py --previous examples/ceramics/strategy/previous.json --current examples/ceramics/strategy/current.json --same-segment
```

В [примере сравнения](../examples/ceramics/comparison.md) по одной фразе Google страница занятия потеряла 10 кликов, а страница цен прибавила 16. В Яндексе при прежней доле кликов показы страницы упали с 640 до 400.

### Сравнить рекомендации ИИ

[`geo.py`](../skills/geo-audit/scripts/geo.py) разбирает [размеченные ответы](../skills/geo-audit/references/sample.md). Для [`compare_geo.py`](../skills/geo-audit/scripts/compare_geo.py) нужны два **исходных файла с ответами и разметкой** за разные даты. Сводки первой команды для сравнения не подходят.

```sh
python skills/geo-audit/scripts/geo.py examples/ceramics/geo/answers.json
python skills/geo-audit/scripts/compare_geo.py --previous examples/ceramics/geo/before.json --current examples/ceramics/geo/after.json
```

В первом файле четыре полученных ответа без подсказки бренда содержат одну рекомендацию студии. В отдельной паре файлов средняя доля рекомендаций по вопросам осталась 50%, хотя ответы на два вопроса изменились в разные стороны. [Как интерпретировать повторы и источники](../skills/geo-audit/references/comparison.md).

### Выбрать страницу для работы

[`strategy.py`](../skills/seo-strategy/scripts/strategy.py) собирает фразы (`collect`), расставляет приоритеты по размеченному исследованию (`plan`) и ищет возможности улучшения по данным Вебмастера (`improve`). Агент сопоставляет задачи клиентов, выдачу и материалы сайта. [Формат исследования и ограничения расчётов](../skills/seo-strategy/references/commands.md).

```sh
python skills/seo-strategy/scripts/strategy.py collect --seed "занятие по керамике" --seed "цена занятия"
python skills/seo-strategy/scripts/strategy.py plan examples/ceramics/strategy/study.json
python skills/seo-strategy/scripts/strategy.py improve examples/ceramics/strategy/current.json --previous examples/ceramics/strategy/previous.json --same-segment
```

В [исследовании для Яндекса](../examples/ceramics/strategy/README.md) первой идёт правка цены. В [плане для Google](../examples/ceramics/growth-plan.md) раньше неё стоит проверка запрета индексации. У этих задач разные цели и основания для выбора.

## Когда нужен доступ к сервисам

- [Обход своего сайта](../skills/seo-audit/references/site.md) включается явно через `--live URL`. Согласуйте верхнюю границу от 1 до 50 страниц одного HTTPS-хоста. По умолчанию 10. Дополнительно читаются robots.txt и не более одной карты.
- [Google Search Console](../skills/google-search-console/references/api.md) требует для чтения API явный `--live` и OAuth-токен из `GSC_ACCESS_TOKEN`. Поддерживаются список ресурсов, поисковые показатели и проверка адреса в индексе.
- [Яндекс](../skills/yandex-analytics/references/api.md) использует `--live` и отдельный доступ для каждого сервиса. Для Вордстата есть [мастер подключения Windows и macOS](../skills/yandex-analytics/references/wordstat-access.md). Платный одиночный GetTop требует `--allow-paid`, а пакетный `run` — `--allow-paid` с кодом согласованной сметы и лимитом на один запуск.

Не помещайте ключи в запрос агенту, командную строку или файлы репозитория. В результатах могут быть частные запросы и параметры ссылок. Перед передачей отчёта проверьте содержимое.

## Проверка набора

Тесты работают на локальных данных. Обращения к сайтам и API в сетевых сценариях имитируются.

```sh
python -B -m unittest discover -s tests -v
```

[Назад к началу работы](../README.md)
