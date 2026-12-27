import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import bot


class TestSizing(unittest.TestCase):
    def test_strong_signal_magnitude(self):
        equity = 100000.0
        prices = {"BTC-PERP.HYPERLIQUID": 60000.0, "ETH-PERP.HYPERLIQUID": 3000.0}
        scores = {"BTC-PERP.HYPERLIQUID": 0.5, "ETH-PERP.HYPERLIQUID": 0.5}
        targets, agg = bot.compute_targets(equity, prices, scores)
        self.assertGreaterEqual(agg, 0.4)
        total = sum(abs(v) for v in targets.values())
        self.assertGreaterEqual(total, 10000.0)  # tens of thousands
        self.assertLessEqual(total, 40000.0 + 1e-6)
        for sym, t in targets.items():
            self.assertLessEqual(abs(t), 18000.0 + 1e-6)

    def test_caps(self):
        equity = 100000.0
        prices = {"BTC-PERP.HYPERLIQUID": 60000.0}
        scores = {"BTC-PERP.HYPERLIQUID": 0.99}
        targets, _ = bot.compute_targets(equity, prices, scores)
        self.assertLessEqual(abs(targets["BTC-PERP.HYPERLIQUID"]), 18000.0 + 1e-6)


class TestScore(unittest.TestCase):
    def test_sign_and_threshold(self):
        rising = [100 + i * 2 for i in range(60)]
        s = bot.compute_signal(rising)
        self.assertGreater(s, 0.15)
        flat = [100.0] * 60
        self.assertEqual(bot.compute_signal(flat), 0.0)  # below threshold -> 0-ish? tanh(0)=0
        # Actually flat trend zero -> 0.0
        falling = [100 - i * 2 for i in range(60)]
        self.assertLess(bot.compute_signal(falling), -0.15)


class TestClipSplitting(unittest.TestCase):
    def test_clip_cap(self):
        # clip_cap_for default 5000
        self.assertEqual(bot.clip_cap_for("X", {}), 5000.0)
        caps = {"X": 2500.0}
        self.assertEqual(bot.clip_cap_for("X", caps), 2500.0)


class TestTagFormat(unittest.TestCase):
    def test_regex(self):
        self.assertTrue(bot.TAG_RE.match("mf1.abcdef12.3"))
        self.assertFalse(bot.TAG_RE.match("mf1.abcdef12"))
        self.assertFalse(bot.TAG_RE.match("foo"))


class TestPostOrder(unittest.TestCase):
    def test_post_method_and_tag(self):
        captured = {}

        def transport(url, method, data, headers):
            captured["url"] = url
            captured["method"] = method
            captured["data"] = data
            captured["headers"] = headers
            return 200, b'{"order":{"id":"o1"},"receipt":{"order_id":"o1"}}'

        ok, counter, accepted, err = bot.place_tagged_order(
            "https://api.example", "key", "abcdef12", 7,
            "BTC-PERP.HYPERLIQUID", "buy", "limit", 100.0,
            notional=1500.0, limit_price=100.03, transport=transport, dry_run=False)
        self.assertTrue(ok)
        self.assertEqual(err, None)
        self.assertEqual(captured["method"], "POST")
        body = json.loads(captured["data"])
        self.assertEqual(body["client_order_id"], "mf1.abcdef12.7")
        self.assertIn("/v1/orders", captured["url"])


class TestGuards(unittest.TestCase):
    def test_daily_loss(self):
        st = bot.PersistedState(day_start_equity=100000.0, day_start_date=bot.utc_date(bot.utc_now()))
        now = bot.utc_now()
        should_flatten, entries = bot.check_guards(st, 98900.0, now)  # -1.1%
        self.assertTrue(should_flatten)
        self.assertFalse(entries)

    def test_profit_lock(self):
        st = bot.PersistedState(day_start_equity=100000.0, day_peak_equity=101600.0,
                                 day_start_date=bot.utc_date(bot.utc_now()))
        # gain then giveback 0.4%
        equity = 101600.0 * (1 - 0.0041)
        should_flatten, entries = bot.check_guards(st, equity, bot.utc_now())
        # day gain >=1.5%? equity 101193 > 101500? no. Need adjust.
        st2 = bot.PersistedState(day_start_equity=100000.0, day_peak_equity=102000.0,
                                  day_start_date=bot.utc_date(bot.utc_now()))
        equity2 = 102000.0 * (1 - 0.0041)
        should_flatten2, entries2 = bot.check_guards(st2, equity2, bot.utc_now())
        self.assertTrue(should_flatten2)

    def test_deadline_flatten_window(self):
        # 30 min before deadline
        now = bot.DEADLINE_TS - 30 * 60
        st = bot.PersistedState(day_start_equity=100000.0, day_start_date=bot.utc_date(now),
                                 all_time_peak=100000.0)
        should_flatten, entries = bot.check_guards(st, 100000.0, now)
        self.assertTrue(should_flatten)
        self.assertFalse(entries)

    def test_fill_assurance_gating(self):
        st = bot.PersistedState(bot_start_ts=bot.utc_now() - 13 * 3600, fills_estimate=5,
                                 day_start_equity=100000.0, day_start_date=bot.utc_date(bot.utc_now()))
        allowed = bot.fill_assurance_allowed(st, 5, 100000.0, bot.utc_now())
        self.assertTrue(allowed)
        # day P&L -0.4% -> not allowed
        st2 = bot.PersistedState(bot_start_ts=bot.utc_now() - 13 * 3600, fills_estimate=5,
                                  day_start_equity=100000.0, day_start_date=bot.utc_date(bot.utc_now()))
        allowed2 = bot.fill_assurance_allowed(st2, 5, 99600.0, bot.utc_now())
        self.assertFalse(allowed2)


class TestMainCopy(unittest.TestCase):
    def test_foreign_cwd(self):
        entry = Path("/data/home/makefun/predicted-perps/entry").resolve()
        src = entry / "PREDICTED.json"
        if not src.exists():
            # create minimal
            src.write_text('{"handle":"x","order":{},"receipt":{}}')
        with tempfile.TemporaryDirectory() as td:
            outdir = Path(td) / "out"
            env = dict(os.environ)
            env["MAKEFUN_BOT_DIR"] = str(entry)
            env["MAKEFUN_OUTPUT_DIR"] = str(outdir)
            subprocess.run([sys.executable, "-P", "-s", str(entry / "main.py")],
                           cwd="/tmp", env=env, check=True)
            dst = outdir / "PREDICTED.json"
            self.assertTrue(dst.exists())
            self.assertEqual(dst.read_bytes(), src.read_bytes())
            self.assertEqual(dst.stat().st_mode & 0o777, 0o644)


if __name__ == "__main__":
    unittest.main()


class TestCancel(unittest.TestCase):
    def test_cancel_only_tagged_open_orders(self):
        captured = {"deletes": []}

        def transport(url, method, data, headers):
            if method == "GET":
                return 200, b'{"items":[{"id":"o1","client_order_id":"mf1.abcdef12.3"},{"id":"o2","client_order_id":"mf1:bindnonce"},{"id":"o3","client_order_id":"mf1.abcdef12.4"}],"has_more":false}'
            if method == "DELETE":
                captured["deletes"].append(url)
                return 202, b'{}'
            return 404, b'{}'

        n = bot.cancel_open_tagged_orders("https://api.example", "key", "abcdef12", transport=transport)
        self.assertEqual(n, 2)
        self.assertTrue(any("o1" in u for u in captured["deletes"]))
        self.assertTrue(any("o3" in u for u in captured["deletes"]))
        self.assertFalse(any("o2" in u for u in captured["deletes"]))
