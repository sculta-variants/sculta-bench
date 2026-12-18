import json
import tempfile
import unittest
from collections import Counter
from pathlib import Path

from runners.gate1_agent_panel import aggregate_agent_panel, build_template_manifest

ROOT = Path(__file__).resolve().parent.parent
SUITE_20_PATH = ROOT / "suites" / "gate1_doc_20.json"
SMOKE_PATH = ROOT / "suites" / "gate1_doc_smoke.json"


class Gate1SuiteTests(unittest.TestCase):
    def test_gate1_doc_20_matches_spec_and_fixtures_exist(self) -> None:
        suite = json.loads(SUITE_20_PATH.read_text(encoding="utf-8"))
        tasks = suite["tasks"]
        self.assertEqual(len(tasks), 20)

        counts = Counter(t["category"] for t in tasks)
        self.assertEqual(
            dict(counts),
            {
                "Executive / Pitch Slides (16:9)": 6,
                "Data & Comparison Decks": 5,
                "Technical Briefs & Specs (Letter/A4)": 5,
                "Posters & One-Pagers": 4,
            },
        )

        ids = [t["id"] for t in tasks]
        self.assertEqual(len(set(ids)), 20)

        for task in tasks:
            sculta_path = ROOT / task["sculta_fixture"]
            html_path = ROOT / task["html_fixture"]
            pptx_path = ROOT / task["pptx_fixture"]
            self.assertTrue(sculta_path.is_file(), f"missing {sculta_path}")
            self.assertTrue(html_path.is_file(), f"missing {html_path}")
            self.assertTrue(pptx_path.is_file(), f"missing {pptx_path}")

            sculta_text = sculta_path.read_text(encoding="utf-8").lower()
            html_text = html_path.read_text(encoding="utf-8").lower()
            pptx_text = pptx_path.read_text(encoding="utf-8").lower()
            for term in task["required_terms"]:
                needle = term.lower()
                self.assertIn(needle, sculta_text, f"{task['id']} sculta missing {term}")
                self.assertIn(needle, html_text, f"{task['id']} html missing {term}")
                self.assertIn(needle, pptx_text, f"{task['id']} pptx missing {term}")

    def test_smoke_suite_fixtures_exist(self) -> None:
        suite = json.loads(SMOKE_PATH.read_text(encoding="utf-8"))
        self.assertGreaterEqual(len(suite["tasks"]), 3)
        for task in suite["tasks"]:
            self.assertTrue((ROOT / task["sculta_fixture"]).is_file())

    def test_agent_panel_template_and_go_aggregation(self) -> None:
        tpl = build_template_manifest(SUITE_20_PATH, ["model-a", "model-b", "model-c"])
        self.assertEqual(len(tpl["runs"]), 20 * 3 * 3)

        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            records = [
                {
                    "task_id": "exec_01_seed_pitch",
                    "tool": "sculta-doc",
                    "model": "model-a",
                    "completion_tokens": 900,
                    "turns": 2,
                    "repair_turns": 0,
                    "cost_usd": 0.02,
                    "oracle_passed": True,
                    "blind_scores": [5, 4],
                    "degenerate": False,
                },
                {
                    "task_id": "exec_01_seed_pitch",
                    "tool": "chrome-html",
                    "model": "model-a",
                    "completion_tokens": 2400,
                    "turns": 5,
                    "repair_turns": 3,
                    "cost_usd": 0.07,
                    "oracle_passed": True,
                    "blind_scores": [4, 4],
                    "degenerate": False,
                },
                {
                    "task_id": "data_01_benchmark_2col",
                    "tool": "python-pptx",
                    "model": "model-a",
                    "completion_tokens": 2600,
                    "turns": 5,
                    "repair_turns": 3,
                    "cost_usd": 0.08,
                    "oracle_passed": True,
                    "blind_scores": [3, 4],
                    "degenerate": True,
                },
            ]
            (tdir / "panel.json").write_text(json.dumps(records), encoding="utf-8")
            agg = aggregate_agent_panel(SUITE_20_PATH, tdir, verify_artifacts=False)
            self.assertEqual(agg["gate_status"], "GO")
            self.assertEqual(agg["tools"]["sculta-doc"]["pass_rate_pct"], 100.0)
            self.assertEqual(agg["tools"]["python-pptx"]["verified_passes"], 0)


if __name__ == "__main__":
    unittest.main()
