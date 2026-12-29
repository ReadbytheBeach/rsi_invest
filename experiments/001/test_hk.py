from datetime import date, datetime
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import hk


class HongKongTests(unittest.TestCase):
    def test_auction_timeout_is_local_to_the_quote_host(self):
        with TemporaryDirectory() as tmp, patch.object(hk, "urlopen") as request:
            for host, timeout in [("push2.eastmoney.com", 4), ("query1.finance.yahoo.com", 10)]:
                hk.read_public(Path(tmp) / "test", "https://" + host + "/api/qt/stock/get?secid=116.01810")
                self.assertEqual(request.call_args.kwargs["timeout"], timeout)

    def test_calendar(self):
        eve = hk.session(date(2026, 12, 27))
        self.assertEqual(str(eve), "2026-12-24")
        self.assertEqual(str(hk.session(eve, 1)), "2026-12-28")
        self.assertEqual(str(hk.session(date(2026, 12, 31), 1)), "2027-01-04")
        self.assertEqual(str(hk.session(date(2027, 2, 5), 1)), "2027-02-10")

    def test_initial_plan_repeat_and_week_change(self):
        bars = {date(2026, 12, d): (100, px) for d, px in ((18, 100), (23, 110), (24, 121))}
        scores = {"0700.HK": 0.48, "1810.HK": 0.51}
        with TemporaryDirectory() as td, patch.object(hk, "history", return_value=(bars, {})), \
                patch.object(hk, "forecast", return_value=(scores, 500)):
            one = hk.update("2026-12-27", Path(td), None)
            self.assertIn("+21.00%", one["markdown"])
            self.assertIn("+10.00%", one["markdown"])
            self.assertEqual(one["state"]["target"], "1810.HK")
            self.assertEqual(one, hk.update("2026-12-27", Path(td), one["state"]))
            json.dumps(one, allow_nan=False)

    def test_holiday_before_first_session_of_week(self):
        bars = {date(2027, 2, d): (10, d * 10) for d in (4, 5)}
        scores = {"0700.HK": 0.48, "1810.HK": 0.51}
        with TemporaryDirectory() as td, patch.object(hk, "datetime") as clock, \
                patch.object(hk, "history", return_value=(bars, {})), \
                patch.object(hk, "forecast", return_value=(scores, 500)):
            clock.now.return_value = datetime(2027, 2, 9, 19)
            result = hk.update("2027-02-09", Path(td), None)
            self.assertIn("| +25.00% |  | 48.00% |", result["markdown"])
            self.assertEqual(result["state"]["next"], "2027-02-15")


    def test_migrate_flat_only(self):
        legacy = dict(day="2026-12-24", trade=None, count=0, cash=40943.81,
                      next="2026-12-28", scores={"0700.HK": 0.3})
        old = hk._prior(legacy)
        self.assertEqual(old["cash"], 35000)
        self.assertEqual(old["scores"], legacy["scores"])
        for bad in (dict(count=1), dict(cash=35000), dict(day="2026-12-25"), dict(position=1)):
            with self.assertRaises(ValueError):
                hk._prior(dict(legacy, **bad))

    def test_southbound(self):
        self.assertEqual(str(hk.next_day(date(2027, 2, 4))), "2027-02-15")
        self.assertFalse(hk.south(date(2027, 2, 10)))
        self.assertEqual(hk.due(date(2026, 12, 29)), "2027-01-04")
        self.assertEqual(hk.due(date(2027, 2, 24)), "2027-02-26")
        self.assertTrue(hk._window(hk.HALF, "close", "12:15:05"))
        self.assertFalse(hk._window(hk.HALF, "close", "16:15:05"))
        self.assertFalse(hk._window(hk.FIRST, "pre", "09:15:00"))

    def test_board_lots_ticks_and_costs(self):
        self.assertEqual(hk.LOTS, {"0700.HK": 100, "1810.HK": 200})
        self.assertEqual(hk._price(25.394), 25.38)
        self.assertEqual(hk._price(365.012, True), 365.2)
        self.assertEqual(hk.costs(5000), dict(stamp=5, sfc=.14, afrc=.01, exchange=.28,
                                             settlement=.21, commission=5, slippage=2.5))
        self.assertEqual(hk.costs(5000.10)["stamp"], 6)

    def test_delayed_quote_and_mismatched_print_rejected(self):
        q = dict(f57="00700", f59=3, f43=359000, f46=359000,
                 f86=int(datetime(2026, 12, 24, 9, 20, 11, tzinfo=hk.HK).timestamp()))
        ticks = dict(code="00700", market=116, details=["09:20:11,359.000,300,0,2"])
        with TemporaryDirectory() as td:
            folder = Path(td)
            (folder / "open-00700.quote").write_text(json.dumps({"data": q}))
            path = folder / "open-00700.ticks"
            path.write_text(json.dumps({"data": ticks}))
            tick = hk._observation("0700.HK", date(2026, 12, 24), "open", folder)
            self.assertEqual(tick["volume"], 300)
            with self.assertRaises(ValueError):
                hk._observation("0700.HK", date(2026, 12, 28), "open", folder)
            ticks["details"] = ["09:20:11,358.800,300,0,2"]
            path.write_text(json.dumps({"data": ticks}))
            with self.assertRaises(ValueError):
                hk._observation("0700.HK", date(2026, 12, 24), "open", folder)

    def test_late_snapshot_ignored(self):
        with TemporaryDirectory() as td:
            d = hk.FIRST
            folder = Path(td) / "auctions" / str(d)
            folder.mkdir(parents=True)
            snap = dict(day=str(d), time="09:15:01", stage="pre", items={})
            (folder / "pre.json").write_text(json.dumps(snap))
            self.assertEqual(hk._evidence(Path(td), d), {})


class SouthboundAccounting(unittest.TestCase):
    def setUp(self):
        self.d = hk.FIRST
        self.code = "1810.HK"
        self.old = dict(hk.initial(), day="2026-12-24", next=str(self.d), target=self.code)
        self.cn = dict(day=str(self.d), trading_day=True, eligible=["01810"], eligible_sell=["01810"],
                       quota=1_000_000, quota_time="2026-12-28 09:09:55", ref_buy=.83,
                       ref_sell=.88, settle_sell=.86, settle_buy=.85)
        self.snap = {
            "pre": {"cn": self.cn, "time": "09:10:09", "items": {self.code: dict(ref=25, buy=25.2, sell=24.8)}},
            "open": {"items": {self.code: dict(at="09:21:54", price=25, volume=3000)}},
            "preclose": {"items": {self.code: dict(ref=26, sell=25.8)}},
            "close": {"items": {self.code: dict(at="16:08:05", price=26, volume=6000)}},
        }
        self.bars = {self.code: {self.d: (25., 26.)}}

    def run_day(self):
        return hk.simulate(self.old, self.d, self.bars, {}, self.snap, self.cn)

    def test_no_double_count_and_no_early_profit(self):
        s = self.run_day()
        self.assertEqual(s["trade_count"], 2)
        self.assertIsNone(s["position"])
        self.assertEqual(s["equity"], 35000)
        self.assertLess(s["cash"], s["equity"])
        self.assertTrue(s["unverified"])
        self.assertEqual(s, hk.simulate(s, self.d, {}, {}, {}, {}))
        released = hk.simulate(s, date(2026, 12, 30), {}, {}, {}, {})
        self.assertEqual(released["equity"], round(35000 + 5200*.85 - 5000*.86 - s["fees"], 2))
        self.assertFalse(released["unverified"])
        self.assertFalse(released["unsettled"])

    def test_unconfirmed_exit_carries_and_blocks_next_buy(self):
        del self.snap["preclose"]
        s = self.run_day()
        self.assertEqual(s["position"]["qty"], 200)
        self.assertEqual(s["position"]["mark"], 4316)
        self.assertTrue(s["unverified"])
        tomorrow = date(2026, 12, 29)
        self.cn["day"] = str(tomorrow)
        s.update(target=self.code, next=str(tomorrow))
        self.snap["pre"]["items"][self.code].update(ref=26, sell=25.74)
        self.snap["open"]["items"][self.code].update(price=26)
        retry = hk.simulate(s, tomorrow, self.bars, {self.code: {"yahoo": "test"}}, self.snap, self.cn)
        self.assertEqual([t["side"] for t in retry["trades"]], ["sell"])
        self.assertIsNone(retry["position"])

    def test_freeze_detected_issues_and_hold_over_holidays(self):
        del self.snap["preclose"]
        s = self.run_day()
        d = date(2026, 12, 29)
        self.cn["day"] = str(d)
        for event in ("splits", "dividends", None):
            with self.subTest(event=event):
                meta = {"yahoo": "test", "actions": {str(d): [event]} if event else {}}
                blocked = hk.simulate(s, d, self.bars, {self.code: meta}, self.snap, self.cn)
                self.assertTrue(blocked["unverified"])
                self.assertEqual(blocked["trades"], [])
                self.assertTrue(blocked["position"]["review"])
                self.assertEqual(blocked["position"]["mark"], s["position"]["mark"])
                weekend = hk.simulate(blocked, date(2027, 1, 2), {}, {}, {}, {})
                self.assertTrue(weekend["unverified"])
                self.assertEqual(weekend["position"], blocked["position"])

    def test_unverified_does_not_clear_on_holiday(self):
        self.old.update(unverified=True, target=None)
        self.assertTrue(hk.simulate(self.old, date(2027, 1, 1), {}, {}, {}, {})["unverified"])

    def test_no_evidence_no_fill(self):
        for k, value in (("quota", 0), ("quota", 10), ("quota_time", "2026-12-27 09:09:55"),
                         ("eligible", []), ("ref_sell", None), ("settle_buy", 0),
                         ("settle_sell", None), ("trading_day", False)):
            with self.subTest(key=k), patch.dict(self.cn, {k: value}):
                s = self.run_day()
                self.assertEqual(s["cash"], 35000)
                self.assertFalse(s["trades"])
                self.assertTrue(s["notes"])
        for bad in [dict(at="09:30:01"), dict(price=25.2), dict(price=25.01), dict(volume=199)]:
            with patch.dict(self.snap["open"]["items"][self.code], bad):
                self.assertFalse(self.run_day()["trades"])
        self.old["cash"] = 3000
        self.assertFalse(self.run_day()["trades"])

    def test_no_late_buy(self):
        self.d = date(2027, 2, 25)
        self.old["next"] = self.cn["day"] = str(self.d)
        self.cn["quota_time"] = "2027-02-25 09:09:55"
        self.assertFalse(self.run_day()["trades"])


class OpeningCaptureTests(unittest.TestCase):
    """仅在临时目录模拟开市竞价。断连可重试，封存后不可覆盖。"""

    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cache = Path(tmp.name)
        self.day = "2026-12-29"
        self.now = datetime(2026, 12, 29, 9, 26, tzinfo=hk.HK)
        self.calls = []
        self.failure = "once"
        for mock in (patch.object(hk, "datetime", wraps=datetime),
                     patch.object(hk, "read_public", side_effect=self.read_public),
                     patch("time.sleep")):
            mock.start()
            self.addCleanup(mock.stop)
        hk.datetime.now.side_effect = lambda tz: self.now

    def read_public(self, path, url, *args, **kwargs):
        from http.client import RemoteDisconnected
        self.calls.append(path)
        code = "01810" if "01810" in path.name else "00700"
        stamp = self.now.replace(hour=9, minute=21, second=12)
        if path.suffix == ".quote":
            if self.failure == "both_quotes":
                raise RemoteDisconnected()
            if self.failure == "timeout":
                from urllib.error import URLError
                raise URLError(TimeoutError("private message"))
            if self.failure == "temporary_dns":
                import socket
                from urllib.error import URLError
                raise URLError(socket.gaierror(socket.EAI_AGAIN, "private message"))
            if self.failure == "denied":
                from urllib.error import HTTPError
                raise HTTPError(url, 403, "Forbidden", {}, None)
            first = code == "01810" and self.failure == "once" and len(self.paths(".quote")) == 1
            price = 24980 if first else 25000
            data = dict(f57=code, f59=3, f43=price, f46=price, f86=int(stamp.timestamp()))
        else:
            self.assertEqual(path.suffix, ".ticks")
            price = "25.000"
            if code == "01810":
                if self.failure == "invalid":
                    price = "25.020"
                elif self.failure == "deadline":
                    self.now = self.now.replace(minute=27)
                    raise RemoteDisconnected()
                elif self.failure == "always" or len(self.paths(".ticks")) == 1:
                    raise RemoteDisconnected()
            data = dict(code=code, market=116, details=[f"09:21:12,{price},300,0,2"])
        return json.dumps({"data": data}).encode()

    def paths(self, suffix, code="01810"):
        return [p for p in self.calls if p.suffix == suffix and code in p.name]

    def test_retry_fetches_a_new_pair_only_for_failed_stock(self):
        snap = hk.capture(self.cache, self.day, "open")
        self.assertEqual(set(snap["items"]), set(hk.NAMES))
        self.assertEqual(snap["attempts"], {"0700.HK": 1, "1810.HK": 2})
        self.assertEqual(snap["received"]["1810.HK"], ["quote", "ticks"])
        self.assertFalse(snap["errors"])
        self.assertEqual(snap["items"]["1810.HK"]["price"], 25.0)
        quotes, ticks = self.paths(".quote"), self.paths(".ticks")
        self.assertEqual(len(quotes), 2)
        self.assertNotEqual(quotes[0].parent, quotes[1].parent)
        self.assertEqual([p.parent for p in ticks], [p.parent for p in quotes])
        for suffix in (".quote", ".ticks"):
            self.assertEqual(len(self.paths(suffix, "00700")), 1)

    def test_both_quote_connections_dropped_before_any_tick(self):
        self.failure = "both_quotes"
        snap = hk.capture(self.cache, self.day, "open")
        self.assertEqual(snap["items"], {})
        self.assertEqual(snap["attempts"], {code: 2 for code in hk.NAMES})
        self.assertEqual(snap["received"], {code: [] for code in hk.NAMES})
        self.assertEqual(snap["errors"], [code+" RemoteDisconnected" for code in hk.NAMES])
        self.assertEqual([p.suffix for p in self.calls], [".quote"] * 4)

    def test_access_denied_is_not_retried(self):
        self.failure = "denied"
        snap = hk.capture(self.cache, self.day, "open")
        self.assertEqual(snap["attempts"], {code: 1 for code in hk.NAMES})
        self.assertEqual(len(self.calls), 2)

    def test_wrapped_timeout_is_classified_and_retried(self):
        self.failure = "timeout"
        snap = hk.capture(self.cache, self.day, "open")
        self.assertEqual(snap["attempts"], {code: 2 for code in hk.NAMES})
        self.assertEqual(snap["errors"], [code+" TimeoutError" for code in hk.NAMES])

    def test_temporary_name_resolution_failure_is_retried_once(self):
        self.failure = "temporary_dns"
        snap = hk.capture(self.cache, self.day, "open")
        self.assertEqual(snap["attempts"], {code: 2 for code in hk.NAMES})
        self.assertEqual(snap["errors"], [code+" TemporaryNetworkError" for code in hk.NAMES])

    def test_persistent_disconnect_seals_once(self):
        self.failure = "always"
        snap = hk.capture(self.cache, self.day, "open")
        self.assertEqual(set(snap["items"]), {"0700.HK"})
        self.assertIn("1810.HK RemoteDisconnected", snap["errors"])
        self.assertEqual(snap["received"]["1810.HK"], ["quote"])
        self.assertEqual((len(self.paths(".quote")), len(self.paths(".ticks"))), (2, 2))
        path = self.cache / "auctions" / self.day / "open.json"
        saved, attempts = path.read_bytes(), self.calls.copy()
        self.failure = "once"
        self.now = self.now.replace(minute=28)
        self.assertEqual(hk.capture(self.cache, self.day, "open"), snap)
        self.assertEqual((path.read_bytes(), self.calls), (saved, attempts))

    def test_no_retry_at_092700(self):
        self.failure = "deadline"
        snap = hk.capture(self.cache, self.day, "open")
        self.assertNotIn("1810.HK", snap["items"])
        self.assertEqual((len(self.paths(".quote")), len(self.paths(".ticks"))), (1, 1))

    def test_mismatched_print_is_not_a_transport_failure(self):
        self.failure = "invalid"
        snap = hk.capture(self.cache, self.day, "open")
        self.assertNotIn("1810.HK", snap["items"])
        self.assertIn("1810.HK ValueError", snap["errors"])
        self.assertEqual(snap["received"]["1810.HK"], ["quote", "ticks"])
        self.assertEqual((len(self.paths(".quote")), len(self.paths(".ticks"))), (1, 1))


if __name__ == "__main__":
    unittest.main()
