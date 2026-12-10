"""Proof test for 2.0 feature 8 (v2 #9):
Referee accuracy >= 95% on a labelled set of 120 diverse real vs fake/blocked cases
(both structured row judging and page-mode falseok judging).
"""
from __future__ import annotations

import json
import unittest
from pathlib import Path

from scrapeoff.config import BenchSpec, Config, FieldSpec, Input, ScraperSpec
from scrapeoff.measure import evaluate
from scrapeoff.page import check_page_falseok

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "referee_labelled.jsonl"


def evaluate_referee_labelled(fixture_path: Path = FIXTURE) -> dict:
    """Run scrapeoff's referee (page judge + structured row judge) on every labelled case in fixture_path."""
    cases = [json.loads(l) for l in fixture_path.read_text(encoding="utf-8").splitlines() if l.strip()]
    tp = fp = tn = fn = 0
    errors: list[dict] = []

    # Separate page cases, single-row structured cases, and batch structured cases
    for c in cases:
        cid = c["id"]
        kind = c["kind"]
        expected_fake = (c["expected"] == "fake")
        if kind == "page":
            res = check_page_falseok(
                c.get("content") or "",
                status=c.get("status"),
                headers=c.get("headers"),
                url=c.get("url"),
                final_url=c.get("final_url"),
                fmt=c.get("format"),
            )
            pred_fake = (res["verdict"] != "ok")
            detail = f"verdict={res['verdict']} ({res['reason']})"
        elif kind == "row":
            fields_cfg = c.get("fields") or {
                "id": {"type": "text", "required": True},
                "title": {"type": "text", "required": True},
                "body": {"type": "text"},
                "price": {"type": "money"},
                "author": {"type": "text"},
                "url": {"type": "url"},
            }
            fspecs = {k: FieldSpec(k, v.get("type", "text"), required=v.get("required", False)) for k, v in fields_cfg.items()}
            inps = [Input(str(x)) for x in c["inputs"]]
            cfg = Config(
                path=Path("scrapeoff.toml"),
                bench=BenchSpec(name=cid, inputs="in.txt", mode=c.get("mode", "detail"), key=c.get("key", "id"), repeats=1, repeat_delay_s=0),
                fields=fspecs,
                scrapers=[ScraperSpec("s1", "command", command=["echo", "{inputs:file}"], input_field=c.get("input_field", "id"))],
                inputs=inps,
                raw={"config_version": 1, "bench": {"name": cid, "inputs": "in.txt"}, "fields": fields_cfg, "scraper": [{"name": "s1", "command": ["echo", "{inputs:file}"]}]},
            )
            runs = [{"scraper": "s1", "repeat": 0, "input_index": None, "status": "ok", "duration_s": 1.0,
                     "row_count": len(c["rows"]), "cost": {"basis": None}}]
            rows = [{"run": 0, "scraper": "s1", "repeat": 0, "input_index": i, "link": "exact", "row": r}
                    for i, r in enumerate(c["rows"])]
            m = evaluate(cfg, {"runs": runs, "interrupted": False}, rows)
            sm = m["scrapers"]["s1"]
            target_idx = c.get("target_index", 0)
            target_inp = sm["inputs"][target_idx]
            # Target row is judged fake/rejected if unresolved (not good) or flagged fake
            pred_fake = (target_inp["good_rows"] == 0)
            detail = f"good_rows={target_inp['good_rows']} fake_reasons={sm['fake_rows']['by_reason']}"
        else:
            raise ValueError(f"unknown kind {kind}")

        if expected_fake and pred_fake:
            tp += 1
        elif not expected_fake and not pred_fake:
            tn += 1
        elif not expected_fake and pred_fake:
            fp += 1
            errors.append({"id": cid, "expected": "ok", "got": "fake", "detail": detail})
        else:
            fn += 1
            errors.append({"id": cid, "expected": "fake", "got": "ok", "detail": detail})

    total = tp + tn + fp + fn
    acc = (tp + tn) / total if total else 0.0
    prec = tp / (tp + fp) if (tp + fp) else 1.0
    rec = tp / (tp + fn) if (tp + fn) else 1.0
    f1 = (2 * prec * rec / (prec + rec)) if (prec + rec) else 0.0
    return {
        "total": total,
        "tp": tp, "tn": tn, "fp": fp, "fn": fn,
        "accuracy": round(acc, 6),
        "precision": round(prec, 6),
        "recall": round(rec, 6),
        "f1": round(f1, 6),
        "errors": errors,
    }


class C3RefereeAccuracyTests(unittest.TestCase):
    def test_referee_accuracy_at_least_95pct_on_120_labelled_cases(self):
        self.assertTrue(FIXTURE.is_file(), f"Missing fixture {FIXTURE}")
        res = evaluate_referee_labelled(FIXTURE)
        self.assertGreaterEqual(res["total"], 100)
        self.assertGreaterEqual(
            res["accuracy"], 0.95,
            f"Referee accuracy {res['accuracy']*100:.2f}% < 95% (tp={res['tp']} tn={res['tn']} fp={res['fp']} fn={res['fn']}); errors={res['errors'][:10]}",
        )
        self.assertGreaterEqual(res["precision"], 0.93)
        self.assertGreaterEqual(res["recall"], 0.93)


if __name__ == "__main__":
    unittest.main()
