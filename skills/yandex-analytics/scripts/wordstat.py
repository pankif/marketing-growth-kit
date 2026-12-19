"""Вордстат. Сначала бесплатная смета, затем отдельный запуск с лимитом в рублях."""

import argparse
from datetime import date, datetime, timedelta, timezone
import hashlib
import http.client
import json
from pathlib import Path
import re
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    import yandex
    import wordstat_history as history
    import wordstat_keys as keys
finally:
    sys.path.pop(0)


# Per call, including VAT. See https://aistudio.yandex.ru/ru/docs/search-api/pricing
TOP_KOPECKS = 2
HISTORY_KOPECKS = 2
DEVICES = ("all", "phone", "tablet", "desktop")


class Problem(ValueError):
    """A message safe to display without exposing the input or credentials."""


def budget(value):
    match = re.fullmatch(r"([0-9]{1,12})(?:[.,]([0-9]{1,2}))?", value)
    if not match:
        raise argparse.ArgumentTypeError("Укажите рубли с точностью до копейки, например 0.50")
    return int(match[1]) * 100 + int((match[2] or "").ljust(2, "0"))


def rub(amount):
    return f"{amount // 100}.{amount % 100:02d}"


def phrase(text):
    if not isinstance(text, str) or not text.strip():
        raise Problem("Ожидалась непустая поисковая фраза.")
    return " ".join(text.split())


def plan_id(quote):
    fields = {k: v for k, v in quote.items() if k != "plan_id"}
    return hashlib.sha256(json.dumps(fields, sort_keys=True).encode()).hexdigest()[:16]


def valid_segment(limit, region, device):
    return (type(limit) is int and 1 <= limit <= 2000 and device in DEVICES
            and (region is None or (type(region) is int and region > 0)))


def preview(args):
    if not valid_segment(args.limit, args.region, args.device):
        raise Problem("Проверьте --limit (1–2000) и --region (положительный ID).")
    seeds = {}
    duplicates = 0
    lines = args.phrases.read_text(encoding="utf-8-sig").splitlines()
    for line, text in enumerate(lines, 1):
        if not text.strip():
            continue
        seed = phrase(text)
        if len(seed) > 400 or not seed.isprintable():
            raise Problem(f"Строка {line}. Допускается до 400 печатных символов.")
        if args.years and re.search(r'["!\[\]()|]|(?:^|\s)-', seed):
            raise Problem(f"Строка {line}. Для истории по месяцам доступен только оператор +. "
                          "Вынесите фразу в отдельный список с --years 0.")
        if seed.casefold() in seeds:
            duplicates += 1
        seeds.setdefault(seed.casefold(), seed)
    if not seeds:
        raise Problem("Запишите хотя бы одну фразу в файл UTF-8.")
    ordered = list(seeds.values())
    start = end = None
    if args.years:
        current = datetime.now(timezone.utc).date().replace(day=1)
        start = current.replace(year=current.year - args.years).isoformat()
        end = (current - timedelta(days=1)).isoformat()
    cost = TOP_KOPECKS + (HISTORY_KOPECKS if args.years else 0)
    n = min(len(ordered), args.budget_rub // cost)
    monthly_calls = n if args.years else 0
    quote = {
        "selected": ordered[:n], "deferred": ordered[n:], "duplicates_removed": duplicates,
        "region": args.region, "device": args.device, "limit": args.limit,
        "from_date": start, "to_date": end,
        "calls": {"GetTop": n, "GetDynamics": monthly_calls},
        "cost_rub": {"GetTop": rub(n * TOP_KOPECKS), "GetDynamics": rub(monthly_calls * HISTORY_KOPECKS)},
        "budget_rub": rub(args.budget_rub), "estimated_rub": rub(n * cost),
        "remaining_rub": rub(args.budget_rub - n * cost),
        "full_list_rub": rub(len(ordered) * cost),
    }
    quote["plan_id"] = plan_id(quote)
    return quote


def save(path, data):
    with path.open("x", encoding="utf-8") as file:
        json.dump(data, file, ensure_ascii=False, allow_nan=False)
        file.write("\n")


def requests(quote):
    for index, seed in enumerate(quote["selected"], 1):
        body = {"phrase": seed, "devices": ["DEVICE_" + quote["device"].upper()]}
        if quote["region"]:
            body["regions"] = [str(quote["region"])]
        yield index, "GetTop", TOP_KOPECKS, "topRequests", "top", {
            **body, "numPhrases": quote["limit"],
        }
        if quote["from_date"]:
            yield index, "GetDynamics", HISTORY_KOPECKS, "dynamics", "dynamics", {
                **body, "period": "PERIOD_MONTHLY",
                "fromDate": quote["from_date"] + "T00:00:00Z",
                "toDate": quote["to_date"] + "T00:00:00Z",
            }


def collect(args, quote):
    if args.allow_paid != quote["plan_id"]:
        raise Problem("Смета изменилась или указан неверный код. Повторите plan.")
    if not quote["selected"]:
        raise Problem("В лимит не помещается ни одна фраза. Запросов не было.")
    folder_id, key = keys.credentials()
    args.out.mkdir(mode=0o700)
    save(args.out / "batch.json", {
        "source": "api", "started_at": datetime.now(timezone.utc).isoformat(), "plan": quote,
    })
    receipt = {"attempts": 0, "max_charge_rub": "0.00", "deferred": quote["deferred"],
               "stopped_at": None}
    spent = 0
    for index, method, cost, endpoint, suffix, body in requests(quote):
        if receipt["attempts"]:
            time.sleep(0.11)
        if spent + cost > args.budget_rub:
            raise Problem("Недостаточно бюджета.")
        receipt["attempts"] += 1
        spent += cost
        receipt["max_charge_rub"] = rub(spent)
        try:
            raw = yandex.fetch("wordstat", "/v2/wordstat/" + endpoint,
                               {**body, "folderId": folder_id}, api_key=key)
            if method == "GetTop":
                top = yandex.wordstat(raw)
                for item in top["results"] + top["associations"]:
                    phrase(item["phrase"])
            else:
                history.observations(raw, history.calendar(quote["from_date"], quote["to_date"]))
            save(args.out / f"{index:04}-{suffix}.json", raw)
        except (OSError, http.client.HTTPException, RuntimeError, ValueError, TypeError,
                KeyError, AttributeError, KeyboardInterrupt) as error:
            receipt["stopped_at"] = {"report": index, "method": method}
            save(args.out / "receipt.json", receipt)
            reason = str(error) if re.fullmatch(r"wordstat: HTTP \d{3}", str(error)) else "Сбой"
            raise Problem(f"{reason} на фразе №{index} ({method}). Остановка без повтора. "
                          f"Оценка до {rub(spent)} ₽. Проверьте списание в Billing.") from None
    save(args.out / "receipt.json", receipt)
    return receipt


def load_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def read_plan(batch):
    plan = batch["plan"]
    seeds = yandex.array(plan["selected"])
    if not seeds or batch["source"] not in ("api", "example", "files"):
        raise Problem("Проверьте источник и список фраз в batch.json.")
    if batch["source"] == "api" and plan.get("plan_id") != plan_id(plan):
        raise Problem("Смета в batch.json изменена. Восстановите порядок фраз и параметры сбора.")
    if not valid_segment(plan["limit"], plan["region"], plan["device"]):
        raise Problem("Проверьте регион, устройство и лимит в batch.json.")
    ordered = seeds + yandex.array(plan["deferred"])
    if len({phrase(seed).casefold() for seed in ordered}) != len(ordered):
        raise Problem("Уберите повторяющиеся исходные фразы из batch.json.")
    started = datetime.fromisoformat(batch["started_at"])
    if not started.tzinfo or (plan["from_date"] is None) != (plan["to_date"] is None):
        raise Problem("Проверьте время сбора с часовым поясом и обе даты истории в batch.json.")
    if plan["to_date"] is not None and date.fromisoformat(plan["to_date"]) >= started.astimezone(timezone.utc).date():
        raise Problem("Для сравнения нужны месяцы, завершённые до начала сбора.")
    return plan


def report(folder):
    batch = load_json(folder / "batch.json")
    plan = read_plan(batch)
    seeds = plan["selected"]
    queries = {}
    reports = []
    missing = []
    days = history.calendar(plan["from_date"], plan["to_date"]) if plan["from_date"] else None

    def evidence_for(query):
        return queries.setdefault(query.casefold(), {"query": query, "evidence": []})["evidence"]

    for index, seed in enumerate(seeds, 1):
        evidence_for(phrase(seed)).append({"source": "seed", "report": index})
    for index, seed in enumerate(seeds, 1):
        row = {"report": index, "seed": seed, "total_count": None}
        path = folder / f"{index:04}-top.json"
        if path.is_file():
            top = yandex.wordstat(load_json(path))
            row["total_count"] = top["total_count"]
            for field, kind in (("results", "wordstat"), ("associations", "association")):
                # Only rows of this source and report can be identical observations.
                seen = set()
                for item in top[field]:
                    query = phrase(item["phrase"])
                    key = (query.casefold(), item["count"])
                    if key not in seen:
                        evidence_for(query).append({"source": kind, "report": index, "count": item["count"]})
                        seen.add(key)
        else:
            missing.append(path.name)
        if days:
            path = folder / f"{index:04}-dynamics.json"
            row["seasonality"] = None
            if path.is_file():
                row["seasonality"] = history.seasonality(load_json(path), days)
            else:
                missing.append(path.name)
        reports.append(row)
    expected = len(seeds) * (2 if days else 1)
    return {
        "source": batch["source"], "started_at": batch["started_at"],
        "plan": {k: plan[k] for k in ("region", "device", "limit", "from_date", "to_date", "deferred")},
        "coverage": {"expected": expected, "available": expected - len(missing), "missing": missing},
        "reports": reports, "queries": list(queries.values()),
    }


def job_options(job):
    job.add_argument("phrases", type=Path, help="Список фраз, по одной на строку, UTF-8")
    job.add_argument("--budget-rub", type=budget, required=True, help="Лимит на запуск в рублях")
    job.add_argument("--region", type=int, help="Один ID региона, иначе все регионы")
    job.add_argument("--years", type=int, choices=[0, 2, 3, 4, 5], default=0,
                     help="Помесячная история за полные месяцы. По умолчанию только GetTop")
    job.add_argument("--device", choices=DEVICES, default="all")
    job.add_argument("--limit", type=int, default=50, help="Число фраз GetTop на запрос (1–2000)")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    commands = parser.add_subparsers(dest="command", required=True)
    job_options(commands.add_parser("plan", help="Посчитать стоимость без сети", allow_abbrev=False))
    run = commands.add_parser("run", help="Платный сбор по согласованной смете", allow_abbrev=False)
    job_options(run)
    run.add_argument("--live", action="store_true", required=True)
    run.add_argument("--allow-paid", required=True, metavar="PLAN_ID", help="Код из plan")
    run.add_argument("--out", type=Path, required=True, help="Новая папка для результатов")
    replay = commands.add_parser("report", help="Разобрать папку с ответами без сети", allow_abbrev=False)
    replay.add_argument("folder", type=Path)
    commands.add_parser("status", help="Проверить наличие доступа локально", allow_abbrev=False)
    commands.add_parser("setup", help="Сохранить доступ в Windows или macOS", allow_abbrev=False)
    args, unknown = parser.parse_known_args(argv)
    if unknown:
        parser.error("Неизвестный параметр. См. --help. Доступ вводится только в мастере setup.")
    try:
        if args.command == "status":
            result = keys.status()
        elif args.command == "setup":
            result = keys.setup()
        elif args.command == "report":
            result = report(args.folder)
        else:
            result = preview(args)
            if args.command == "run":
                result = collect(args, result)
        print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
    except (Problem, RuntimeError) as error:
        parser.error(str(error))
    except FileExistsError:
        parser.error("Папка уже существует. Выберите новую папку или пересчитайте отчёт без сети.")
    except (OSError, UnicodeError):
        parser.error("Проверьте путь, права и кодировку UTF-8.")
    except (ValueError, KeyError, TypeError, AttributeError, OverflowError):
        parser.error("Проверьте формат batch.json и исходных ответов Вордстата.")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
