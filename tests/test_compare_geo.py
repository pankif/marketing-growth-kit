"""Compare saved reports through the public offline CLI in an isolated directory."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "skills/geo-audit/scripts/compare_geo.py"
EXAMPLE = ROOT / "examples/ceramics"
PYTHON = [sys.executable, "-I", "-S", "-B", "-X", "utf8"]


def run_cli(script, *args):
    with tempfile.TemporaryDirectory() as work:
        flags = []
        for i, value in enumerate(args):
            if isinstance(value, dict):
                path = Path(work) / f"отчёт {i}.json"
                path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8-sig")
                value = path
            flags.append(str(value))
        return subprocess.run([*PYTHON, str(script), *flags], encoding="utf-8", cwd=work,
                              capture_output=True, timeout=10)


def wave(day, *observations):
    return {"market": "Казань", "language": "ru",
            "brands": [{"name": "Пласт", "aliases": ["Plast"], "domains": ["studio.example"]}],
            "observations": [{"date": day, "model": "Демо", "engine": "Пример", "mode": "web",
                              "id": f"{day}-{i}", **row} for i, row in enumerate(observations)]}


def reply(question, verdict="absent", **extra):
    answers = {"recommend": "Советую Пласт.", "against": "Не берите Пласт.",
               "neutral": "Есть Пласт.", "absent": "Сравните цены.", "unclear": "Пласт?"}
    answer = answers[verdict]
    review = {"verdict": verdict}
    if verdict not in ("absent", "unclear"):
        review["quote"] = answer
    return {"question": question, "status": "ok", "answer": answer,
            "reviews": {"Пласт": review}, **extra}


class CompareGeoTest(unittest.TestCase):
    def compare(self, before, after, *, error=False):
        args = ["--previous", before, "--current", after]
        result = run_cli(SCRIPT, *args)
        if error:
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertFalse(result.stdout)
            self.assertNotIn("Traceback", result.stderr)
            return result.stderr
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_pairs_same_question_across_repeats_and_keeps_recommendations_distinct_from_mentions(self):
        old = wave("2026-07-12", reply("Где чашки?", "neutral"), reply("Где ЧАШКИ?", "against"))
        new = wave("2026-07-19", reply("Где  чашки?", "recommend"), reply("Где чашки?"))
        result = self.compare(old, new)
        self.assertEqual(result["dates"], ["2026-07-12", "2026-07-19"])
        group, = result["groups"]
        self.assertFalse(group["prompted"])
        row, = group["questions"]
        self.assertEqual(row["question"], "Где чашки?")
        self.assertEqual(row["previous"]["answers"], 2)
        self.assertEqual(row["current"]["brands"]["Пласт"]["recommendation_ids"], ["2026-07-19-0"])
        change = row["changes"]["Пласт"]
        self.assertEqual(change["recommendation_change_pp"], 50)
        self.assertEqual(change["mention_change_pp"], -50)
        self.assertEqual(change["against_change_pp"], -50)

    def test_incomplete_reviews_different_counts_and_failed_runs_do_not_become_losses(self):
        old = wave("2026-07-12", *(reply(q, "recommend") for q in ("a", "b", "c", "d", "e")))
        new = wave("2026-07-19", reply("a", "unclear"), reply("b", reviews={}), reply("c"), reply("c"),
                   {"question": "d", "status": "refused"}, reply("e"), {"question": "e", "status": "error"})
        rows = {r["question"]: r for r in self.compare(old, new)["groups"][0]["questions"]}
        for row in rows.values():
            self.assertIsNone(row["changes"]["Пласт"]["recommendation_change_pp"])
        self.assertEqual(rows["a"]["changes"]["Пласт"]["status"], "needs_review")
        self.assertEqual(rows["b"]["current"]["brands"]["Пласт"]["needs_review"], ["2026-07-19-1"])
        self.assertEqual(rows["c"]["changes"]["Пласт"]["status"], "different_repeats")
        self.assertEqual(rows["d"]["current"]["skipped"], {"refused": 1})
        self.assertEqual(rows["e"]["changes"]["Пласт"]["status"], "skipped_attempts")

    def test_preserves_unpaired_questions_without_mixing_prompts_models_or_search_modes(self):
        old = wave("2026-07-12", reply("Где урок?"), reply("Где чашка?"), reply("Как выбрать Plast?"),
                   reply("Сколько?", model="A"), reply("Где глина?", mode="offline"))
        new = wave("2026-07-19", reply("Где урок?"), reply("Где ваза?"), reply("Как выбрать Plast?"),
                   reply("Сколько?", model="B"), reply("Где глина?", mode="web"),
                   reply("Где чашка?", prompted=True))
        result = self.compare(old, new)
        self.assertEqual(len(result["groups"]), 5)
        plain, = [g for g in result["groups"] if not g["prompted"] and g["model"] == "Демо"
                  and g["mode"] == "web"]
        self.assertEqual([r["question"] for r in plain["questions"]], ["Где урок?"])
        self.assertEqual(plain["only_previous"], ["Где чашка?"])
        self.assertCountEqual(plain["only_current"], ["Где глина?", "Где ваза?"])
        hinted, = [g for g in result["groups"] if g["prompted"]]
        self.assertEqual(hinted["questions"][0]["question"], "Как выбрать Plast?")
        self.assertEqual(hinted["only_current"], ["Где чашка?"])
        self.assertEqual(sum(len(g["questions"]) for g in result["groups"]), 2)

    def test_refuses_different_definitions_dates_and_unverified_quotes_privately(self):
        old = wave("2026-07-12", reply("секрет"))
        new = wave("2026-07-19", reply("секрет", "recommend"))
        for patch in ({"language": "en"}, {"market": "Москва"},
                      {"brands": [{**new["brands"][0], "domains": ["else.example"]}]},
                      {"brands": [{**new["brands"][0], "aliases": []}]},
                      {"observations": old["observations"] + new["observations"]}):
            with self.subTest(field=next(iter(patch))):
                message = self.compare(old, {**new, **patch}, error=True)
                self.assertNotIn("секрет", message)
        self.compare(new, old, error=True)
        self.compare(old, old, error=True)
        new["observations"][0]["reviews"]["Пласт"]["quote"] = "секрет Пласт"
        self.assertNotIn("секрет", self.compare(old, new, error=True))

    def test_counts_a_source_host_once_per_answer_and_keeps_unknown_links_separate(self):
        old = wave("2026-07-12", reply("Где?", sources=["https://mag.example/1", "https://mag.example/2",
                                                        "https://store.studio.example/a",
                                                        "https://otherstudio.example/b"]),
                   reply("Ещё?"), reply("Когда?", sources=[]))
        new = wave("2026-07-19", reply("Где?", "recommend", sources=["https://clay.example/x"]),
                   reply("Ещё?", sources=[]), reply("Когда?", sources=["https://studio.example"]))
        for data in (old, new):
            data["brands"].append({"name": "Круг", "domains": ["clay.example"]})
        result = self.compare(old, new)
        rows = {r["question"]: r for r in result["groups"][0]["questions"]}
        row = rows["Где?"]
        hosts = {h["host"]: h for h in row["source_hosts"]}
        self.assertTrue(row["sources_comparable"])
        self.assertEqual(hosts["mag.example"]["previous_ids"], ["2026-07-12-0"])
        self.assertEqual(hosts["clay.example"]["current_ids"], ["2026-07-19-0"])
        self.assertEqual(hosts["clay.example"]["brand"], "Круг")
        self.assertIsNone(hosts["otherstudio.example"]["brand"])
        self.assertEqual(hosts["store.studio.example"]["brand"], "Пласт")
        self.assertEqual(row["changes"]["Пласт"]["recommendation_change_pp"], 100)
        self.assertEqual(row["changes"]["Пласт"]["link_change_pp"], -100)
        self.assertIsNone(row["changes"]["Круг"]["recommendation_change_pp"])
        self.assertEqual(row["changes"]["Круг"]["link_change_pp"], 100)
        self.assertFalse(rows["Ещё?"]["sources_comparable"])
        self.assertIsNone(rows["Ещё?"]["changes"]["Пласт"]["link_change_pp"])
        self.assertEqual(rows["Когда?"]["changes"]["Пласт"]["link_change_pp"], 100)

    def test_equal_question_weight_and_no_headline_rate_for_a_changed_or_unreviewed_set(self):
        old = wave("2026-07-12", reply("А?"), reply("А?"), reply("А?"), reply("Б?", "recommend"))
        new = wave("2026-07-19", reply("А?", "recommend"), reply("А?", "recommend"),
                   reply("А?", "recommend"), reply("Б?"))
        group, = self.compare(old, new)["groups"]
        summary = group["recommendations"]["Пласт"]
        self.assertEqual(summary["comparable_questions"], 2)
        self.assertEqual(summary["previous_pct"], 50)
        self.assertEqual(summary["current_pct"], 50)
        self.assertEqual(summary["change_pp"], 0)
        self.assertTrue(group["questions"][1]["single_run"])
        for last in (reply("Б?", "unclear"), reply("В?")):
            new["observations"][-1].update(last)
            summary = self.compare(old, new)["groups"][0]["recommendations"]["Пласт"]
            self.assertEqual(summary["comparable_questions"], 1)
            self.assertIsNone(summary["change_pp"])
            self.assertIsNone(summary["current_pct"])
            self.assertIsNone(summary["previous_pct"])


if __name__ == "__main__":
    unittest.main()
