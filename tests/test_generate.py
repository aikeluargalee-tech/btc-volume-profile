import os
import sys
import tempfile
import unittest
from datetime import datetime, timezone

SCRIPTS_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "scripts"))
if SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, SCRIPTS_DIR)

import generate as gen  # noqa: E402


def make_kline(open_p, high_p, low_p, close_p, vol=100.0, taker_buy=50.0, ts=1700000000000):
    return [ts, str(open_p), str(high_p), str(low_p), str(close_p), str(vol), ts + 3599999, "0", 10, str(taker_buy), "0", "0"]


class TestVolumeProfileMath(unittest.TestCase):
    def test_build_bins_and_compute_va_coverage(self):
        klines = [
            make_kline(60000, 60150, 59950, 60100, vol=100),
            make_kline(60100, 60250, 60050, 60200, vol=300),
            make_kline(60200, 60350, 60150, 60250, vol=200),
            make_kline(60250, 60450, 60200, 60300, vol=100),
        ]
        bins = gen.build_bins(klines)
        total_vol = sum(bins.values())
        poc, val, vah = gen.compute_va(bins, total_vol)

        self.assertLessEqual(val, poc)
        self.assertLessEqual(poc, vah)
        va_vol = sum(v for p, v in bins.items() if val <= p <= vah)
        self.assertGreaterEqual(va_vol, total_vol * 0.70)


class TestCloseStats(unittest.TestCase):
    def test_excludes_open_candle_and_tracks_last_5(self):
        # VAH = 60500, VAL = 60000
        # 5 closed candles: 1 below, then 3 above, 1 inside, then 1 above;
        # last (open) candle is above VAH and must NOT count as a confirmed close.
        klines = [
            make_kline(60100, 60200, 60050, 60100),  # inside
            make_kline(60550, 60700, 60510, 60600),  # above
            make_kline(60600, 60750, 60550, 60650),  # above
            make_kline(60400, 60500, 60300, 60450),  # inside (breaks streak)
            make_kline(60520, 60700, 60510, 60620),  # above
            make_kline(60620, 60900, 60600, 60850),  # OPEN candle above (excluded)
        ]
        stats = gen.compute_close_stats(klines, vah=60500, val=60000, price=60850)
        self.assertEqual(stats["closes_above_vah"], 1)
        self.assertEqual(stats["closes_below_val"], 0)
        self.assertEqual(stats["closes_above_last_5"], 3)
        self.assertEqual(stats["consecutive_closes_outside_va"], 1)

    def test_excursion_detection_above_below_both_none(self):
        base = [make_kline(60200, 60300, 60100, 60250) for _ in range(6)]
        self.assertIsNone(gen.compute_close_stats(base, 60500, 60000, price=60250)["last_excursion"])

        above = base[:-1] + [make_kline(60400, 60600, 60300, 60350)]
        self.assertEqual(gen.compute_close_stats(above, 60500, 60000, price=60350)["last_excursion"], "ABOVE")

        below = base[:-1] + [make_kline(60100, 60200, 59900, 60150)]
        self.assertEqual(gen.compute_close_stats(below, 60500, 60000, price=60150)["last_excursion"], "BELOW")

        both = base[:-1] + [make_kline(60200, 60650, 59850, 60250)]
        self.assertEqual(gen.compute_close_stats(both, 60500, 60000, price=60250)["last_excursion"], "BOTH")


class TestVerdictEngine(unittest.TestCase):
    def setUp(self):
        self.poc = 60200
        self.vah = 60500
        self.val = 59900
        self.base_stats = {
            "closes_above_vah": 0,
            "closes_below_val": 0,
            "closes_above_last_5": 0,
            "closes_below_last_5": 0,
            "consecutive_closes_outside_va": 0,
            "last_excursion": None,
        }
        self.bull_perp = {"perp_ok": True, "perp_delta_pct": 5.0, "oi_change_pct": 1.2, "funding_rate": 0.01}
        self.bull_spot = {"spot_ok": True, "spot_delta_pct": 4.5}
        self.bear_perp = {"perp_ok": True, "perp_delta_pct": -5.0, "oi_change_pct": -2.0, "funding_rate": -0.01}
        self.bear_spot = {"spot_ok": True, "spot_delta_pct": -4.5}

    def test_false_upper_rejection_regression(self):
        """Inside-value chop with negative delta and NO prior excursion MUST be BALANCED_ROTATION."""
        v = gen.compute_verdict(
            price=60300, poc=self.poc, vah=self.vah, val=self.val,
            close_stats=self.base_stats,
            perp=self.bear_perp, spot=self.bear_spot,
            developing_poc="flat", adx=18.0,
        )
        self.assertEqual(v["verdict"], "BALANCED_ROTATION")
        self.assertEqual(v["bias"], "NEUTRAL")

    def test_bullish_acceptance(self):
        stats = dict(self.base_stats, closes_above_vah=3, closes_above_last_5=4, consecutive_closes_outside_va=3)
        v = gen.compute_verdict(
            price=60700, poc=self.poc, vah=self.vah, val=self.val,
            close_stats=stats, perp=self.bull_perp, spot=self.bull_spot,
            developing_poc="rising", adx=30.0,
        )
        self.assertEqual(v["verdict"], "BULLISH_ACCEPTANCE")
        self.assertEqual(v["bias"], "LONG")
        self.assertEqual(v["status"], "CONFIRMED")
        self.assertGreaterEqual(v["confidence"], 70)

    def test_bearish_acceptance(self):
        stats = dict(self.base_stats, closes_below_val=3, closes_below_last_5=4, consecutive_closes_outside_va=3)
        v = gen.compute_verdict(
            price=59700, poc=self.poc, vah=self.vah, val=self.val,
            close_stats=stats, perp=self.bear_perp, spot=self.bear_spot,
            developing_poc="falling", adx=32.0,
        )
        self.assertEqual(v["verdict"], "BEARISH_ACCEPTANCE")
        self.assertEqual(v["bias"], "SHORT")
        self.assertEqual(v["status"], "CONFIRMED")

    def test_upper_and_lower_rejection(self):
        upper_stats = dict(self.base_stats, last_excursion="ABOVE")
        vu = gen.compute_verdict(
            price=60350, poc=self.poc, vah=self.vah, val=self.val,
            close_stats=upper_stats, perp=self.bear_perp, spot=self.bear_spot,
            developing_poc="falling", adx=22.0,
        )
        self.assertEqual(vu["verdict"], "UPPER_REJECTION")
        self.assertEqual(vu["bias"], "SHORT")

        lower_stats = dict(self.base_stats, last_excursion="BELOW")
        vl = gen.compute_verdict(
            price=60050, poc=self.poc, vah=self.vah, val=self.val,
            close_stats=lower_stats, perp=self.bull_perp, spot=self.bull_spot,
            developing_poc="rising", adx=22.0,
        )
        self.assertEqual(vl["verdict"], "LOWER_REJECTION")
        self.assertEqual(vl["bias"], "LONG")

    def test_no_trade_when_perp_unavailable_and_conflicting(self):
        stats = dict(self.base_stats, closes_above_vah=0)
        perp_down = {"perp_ok": False, "perp_delta_pct": None, "oi_change_pct": None, "funding_rate": None}
        spot_neg = {"spot_ok": True, "spot_delta_pct": -6.0}
        v = gen.compute_verdict(
            price=60650, poc=self.poc, vah=self.vah, val=self.val,
            close_stats=stats, perp=perp_down, spot=spot_neg,
        )
        self.assertEqual(v["verdict"], "NO_TRADE")
        self.assertTrue(any("Futures feed unavailable" in w for w in v["warnings"]))


class TestTradeSetups(unittest.TestCase):
    def test_setups_for_all_verdicts(self):
        poc, vah, val = 60200, 60500, 59900
        self.assertEqual(gen.compute_trade_setups(60200, poc, vah, val, {"verdict": "NO_TRADE"}), [])
        self.assertEqual(gen.compute_trade_setups(60200, poc, vah, val, {"verdict": "BALANCED_ROTATION"}), [])

        bull = gen.compute_trade_setups(60700, poc, vah, val, {"verdict": "BULLISH_ACCEPTANCE"})[0]
        self.assertEqual(bull["direction"], "LONG")
        self.assertEqual(bull["setup_type"], "BREAKOUT_RETEST")
        self.assertLess(bull["stop_loss"], bull["entry"])
        self.assertLess(bull["entry"], bull["t1"])
        self.assertLess(bull["t1"], bull["t2"])
        self.assertGreater(bull["rr_t1"], 0)

        bear = gen.compute_trade_setups(59700, poc, vah, val, {"verdict": "BEARISH_ACCEPTANCE"})[0]
        self.assertEqual(bear["direction"], "SHORT")
        self.assertEqual(bear["setup_type"], "BREAKDOWN_RETEST")
        self.assertGreater(bear["stop_loss"], bear["entry"])
        self.assertGreater(bear["entry"], bear["t1"])
        self.assertGreater(bear["t1"], bear["t2"])
        self.assertGreater(bear["rr_t1"], 0)

        up_rej = gen.compute_trade_setups(60350, poc, vah, val, {"verdict": "UPPER_REJECTION"})[0]
        self.assertEqual(up_rej["direction"], "SHORT")
        self.assertEqual(up_rej["setup_type"], "FAILED_BREAKOUT_FADE")
        self.assertGreater(up_rej["stop_loss"], up_rej["entry"])
        self.assertGreater(up_rej["entry"], up_rej["t1"])
        self.assertGreater(up_rej["t1"], up_rej["t2"])
        self.assertGreater(up_rej["rr_t1"], 0)

        lo_rej = gen.compute_trade_setups(60050, poc, vah, val, {"verdict": "LOWER_REJECTION"})[0]
        self.assertEqual(lo_rej["direction"], "LONG")
        self.assertEqual(lo_rej["setup_type"], "FAILED_BREAKDOWN_FADE")
        self.assertLess(lo_rej["stop_loss"], lo_rej["entry"])
        self.assertLess(lo_rej["entry"], lo_rej["t1"])
        self.assertLess(lo_rej["t1"], lo_rej["t2"])
        self.assertGreater(lo_rej["rr_t1"], 0)


class TestDevelopingPocShapeAdxSession(unittest.TestCase):
    def test_developing_poc_60s_polling_rotates_past_15m(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            sf = os.path.join(tmpdir, "state.json")
            t0 = 1_700_000_000.0
            # Poll every 60s for 20 minutes with POC stepping up at t0+960
            for minute in range(0, 16):
                res = gen.track_developing_poc(60000, state_file=sf, now_ts=t0 + minute * 60)
            self.assertEqual(res, "flat")

            res = gen.track_developing_poc(60250, state_file=sf, now_ts=t0 + 16 * 60)
            self.assertEqual(res, "rising")

    def test_developing_poc_stateless_klines_fallback(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            sf = os.path.join(tmpdir, "fresh_state.json")
            klines = [make_kline(60000, 60100, 59950, 60050, vol=100) for _ in range(22)]
            klines += [make_kline(60500, 60600, 60450, 60550, vol=1000) for _ in range(4)]
            # Older POC ~60000, current POC 60500 -> rising
            self.assertEqual(gen.track_developing_poc(60500, klines=klines, state_file=sf), "rising")

    def test_detect_shape_all_four(self):
        d_bins = {60000: 10, 60050: 30, 60100: 80, 60150: 30, 60200: 10}
        self.assertEqual(gen.detect_shape(d_bins, 60100, 60150, 60050, {"verdict": "BALANCED_ROTATION", "bias": "NEUTRAL"}), "D")

        self.assertEqual(gen.detect_shape(d_bins, 60150, 60200, 60050, {"verdict": "BULLISH_ACCEPTANCE", "bias": "LONG"}), "P")
        self.assertEqual(gen.detect_shape(d_bins, 60050, 60150, 60000, {"verdict": "BEARISH_ACCEPTANCE", "bias": "SHORT"}), "b")

        b_bins = {60000: 20, 60050: 90, 60100: 20, 60150: 10, 60200: 15, 60250: 85, 60300: 20}
        self.assertEqual(gen.detect_shape(b_bins, 60050, 60250, 60050, {"verdict": "BALANCED_ROTATION", "bias": "NEUTRAL"}), "B")

    def test_compute_adx_and_get_session(self):
        # Strong steady uptrend should produce positive ADX > 20
        uptrend = [
            make_kline(60000 + i * 100, 60120 + i * 100, 59980 + i * 100, 60100 + i * 100)
            for i in range(45)
        ]
        adx = gen.compute_adx(uptrend, period=14)
        self.assertGreater(adx, 20.0)

        self.assertEqual(gen.get_session(datetime(2026, 8, 2, 14, 0, tzinfo=timezone.utc)), "WEEKEND")  # Sunday
        self.assertEqual(gen.get_session(datetime(2026, 8, 3, 9, 0, tzinfo=timezone.utc)), "LONDON")    # Monday
        self.assertEqual(gen.get_session(datetime(2026, 8, 3, 15, 0, tzinfo=timezone.utc)), "NY")
        self.assertEqual(gen.get_session(datetime(2026, 8, 3, 2, 0, tzinfo=timezone.utc)), "ASIA")


if __name__ == "__main__":
    unittest.main()
