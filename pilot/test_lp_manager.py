import unittest
from lp_manager import calculate


class Campaign(unittest.TestCase):
    def setUp(self):
        self.cfg = dict(project="DEMO", pools=["A","B"], excluded=["team"],
                        start="2026-12-24", end="2026-12-25", reward_units={"ONE":100,"DEMO":11})
        self.rows = [dict(project="DEMO", day=f"2026-12-{day}", pool=p, wallet=w, usd_micros=str(v))
                     for day,p,w,v in [(24,"A","alice",3),(24,"B","bob",1),(24,"B","left",200),
                                       (25,"A","alice",1),(25,"B","bob",1),(25,"B","team",500)]]

    def test_daily_weight_and_eligibility(self):
        result = calculate(self.cfg, self.rows)
        self.assertEqual([r["wallet"] for r in result], ["alice","bob"])
        self.assertEqual(result[0]["reward_units"], {"ONE":67,"DEMO":7})
        self.assertEqual(result[1]["reward_units"], {"ONE":33,"DEMO":4})

    def test_invalid_inputs(self):
        for change in [dict(project="OTHER"),dict(pool="C"),dict(usd_micros="-1"),dict(day="2026-12-26")]:
            with self.subTest(change=change), self.assertRaises(ValueError):
                calculate(self.cfg, [self.rows[0] | change] + self.rows[1:])

    def test_incomplete_or_duplicate(self):
        for rows in [self.rows[1:], self.rows + self.rows[:1]]:
            with self.assertRaises(ValueError):
                calculate(self.cfg, rows)

    def test_budget_and_order(self):
        for n in range(1,501):
            self.cfg["reward_units"] = {"DEMO": n}
            result = calculate(self.cfg, self.rows)
            self.assertEqual(result, calculate(self.cfg, reversed(self.rows)))
            self.assertEqual(sum(r["reward_units"]["DEMO"] for r in result), n)
