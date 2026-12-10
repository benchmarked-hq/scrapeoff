"""Proof-first tests for 2.0 feature 3 (review #8, v2 #2):
- Blind-trigger cascade simulator `scrapeoff optimize` using falseok's `action` field ONLY (never peeking at truth)
- Halts on `soft_404` (`action == "drop"`) without paying next tier
- Routes `empty_shell` (`render_js`) -> browser tier, `challenge`/`captcha` (`stop`) -> unblocker API (skipping browser)
- Pareto frontier (cost vs coverage/F1), per-domain routing, exports `cascade_policy.json`
"""
from __future__ import annotations

import unittest

from scrapeoff.optimize import simulate_chain


class C3OptimizeTests(unittest.TestCase):
    def test_blind_action_routing_halts_on_soft404_and_skips_chrome_on_challenge(self):
        """Unit proof of action-driven routing:
        - ok (keep) -> accept tier 0, never call tier 1/2
        - soft_404 (drop) -> HALT at tier 0, never pay tier 1/2
        - empty_shell (render_js) -> route to browser tier (tier 1)
        - challenge (stop) -> route directly to API tier (tier 2), skipping browser tier!
        """
        urls = [
            "https://ok.example/1",
            "https://gone.example/404",
            "https://spa.example/app",
            "https://cf.example/protected",
        ]
        per_scraper = {
            "rest": [
                {"input_index": 0, "url": urls[0], "verdict": "ok", "action": "keep", "words": 500, "f1": 0.95, "seconds": 0.5, "status": 200},
                {"input_index": 1, "url": urls[1], "verdict": "soft_404", "action": "drop", "words": 20, "f1": 0.0, "seconds": 0.4, "status": 404},
                {"input_index": 2, "url": urls[2], "verdict": "empty_shell", "action": "render_js", "words": 0, "f1": 0.0, "seconds": 0.3, "status": 200},
                {"input_index": 3, "url": urls[3], "verdict": "challenge", "action": "stop", "words": 15, "f1": 0.0, "seconds": 0.6, "status": 403},
            ],
            "chrome": [
                {"input_index": 0, "url": urls[0], "verdict": "ok", "action": "keep", "words": 500, "f1": 0.95, "seconds": 3.0, "status": 200},
                {"input_index": 1, "url": urls[1], "verdict": "soft_404", "action": "drop", "words": 20, "f1": 0.0, "seconds": 3.0, "status": 404},
                {"input_index": 2, "url": urls[2], "verdict": "ok", "action": "keep", "words": 600, "f1": 0.92, "seconds": 4.0, "status": 200},
                {"input_index": 3, "url": urls[3], "verdict": "challenge", "action": "stop", "words": 15, "f1": 0.0, "seconds": 5.0, "status": 403},
            ],
            "api": [
                {"input_index": 0, "url": urls[0], "verdict": "ok", "action": "keep", "words": 500, "f1": 0.95, "seconds": 10.0, "status": 200},
                {"input_index": 1, "url": urls[1], "verdict": "soft_404", "action": "drop", "words": 20, "f1": 0.0, "seconds": 10.0, "status": 404},
                {"input_index": 2, "url": urls[2], "verdict": "ok", "action": "keep", "words": 600, "f1": 0.92, "seconds": 12.0, "status": 200},
                {"input_index": 3, "url": urls[3], "verdict": "ok", "action": "keep", "words": 700, "f1": 0.90, "seconds": 15.0, "status": 200},
            ],
        }
        costs = {"rest": 0.0, "chrome": 0.5, "api": 2.0}
        roles = {"rest": "http", "chrome": "browser", "api": "api"}
        sim = simulate_chain(["rest", "chrome", "api"], per_scraper, costs, roles=roles)
        # Paid calls: input 0 -> rest only; input 1 -> rest halted (drop); input 2 -> rest->chrome; input 3 -> rest->api (skipped chrome!)
        self.assertEqual(sim["calls_by_tier"]["rest"], 4)
        self.assertEqual(sim["calls_by_tier"]["chrome"], 1)       # ONLY input 2 (skipped input 1 drop & input 3 challenge!)
        self.assertEqual(sim["calls_by_tier"]["api"], 1)    # ONLY input 3 (skipped 0, 1, 2!)
        self.assertEqual(sim["halted_on_drop"], 1)
        self.assertAlmostEqual(sim["coverage"], 3 / 4, places=4)
        # Cost = (4*0 + 1*0.5 + 1*2.0) / 4 = 0.625 / 1k
        self.assertAlmostEqual(sim["cost_per_1k_usd"], 0.625, places=4)


if __name__ == "__main__":
    unittest.main()
