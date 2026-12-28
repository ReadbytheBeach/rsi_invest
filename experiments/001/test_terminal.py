"""离线核验终端读取、时钟与显示，不接触桌面或行情网络。"""
from datetime import datetime, timedelta
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "ops"))
try:
    import terminal
    import terminal_view as view
finally:
    sys.path.pop(0)


NOW = datetime(2026, 12, 29, 9, 33, 10, tzinfo=terminal.review.CN)
RECEIPT = dict(model="gpt-6.3-astra", effort="ultra", time="2026-12-28T19:05:07+08:00",
               day="2026-12-28", status="ok", checks=dict(assets=True, markets=True, profit=True),
               agrees=True)
TIMER = """Id=rsi-invest-intraday.timer
ActiveState=active
LastTriggerUSec=Tue 2026-12-29 09:32:25 +08
NextElapseUSecRealtime=Tue 2026-12-29 09:33:25 +08

Result=success
Id=rsi-invest-intraday.service
ActiveState=inactive
ExecMainExitTimestamp=Tue 2026-12-29 09:32:29 +08
"""


class TerminalTests(unittest.TestCase):
    def test_active_session_only(self):
        for when, allowed in (("2026-12-28 09:00", False), ("2026-12-29 08:58", False),
                              ("2026-12-29 08:59", True), ("2026-12-29 12:30", True),
                              ("2026-12-29 16:19", True), ("2026-12-29 16:20", False),
                              ("2027-01-01 09:30", False), ("2027-01-17 09:30", False),
                              ("2027-02-26 13:30", True), ("2027-03-01 09:30", False)):
            self.assertEqual(terminal.scheduled(datetime.fromisoformat(when)), allowed, when)

    def test_timer_and_service_have_different_states(self):
        timers = terminal.parse_timers(TIMER)
        self.assertEqual(timers[0], dict(label="交易时钟", active=True, last="12-29 09:32:29",
                                         next="12-29 09:33:25", result="正常"))
        self.assertFalse(timers[1]["active"])
        self.assertEqual(terminal.parse_timers(TIMER.replace("success", "exit-code"))[0]["result"], "失败")
        self.assertEqual(terminal.parse_timers(TIMER.replace("inactive", "activating"))[0]["result"], "执行中")

    def test_review_only_after_receipt(self):
        def model(record):
            return terminal.model_status(record, RECEIPT["day"], NOW)
        self.assertTrue(model(RECEIPT)["verified"])
        for change in (dict(model="other"), dict(effort="low"), dict(checks={}),
                       dict(agrees=False), dict(time="2026-12-29T19:05:06+08:00"),
                       dict(status="running"), dict(day="2026-12-29")):
            state = model(dict(RECEIPT, **change))
            self.assertFalse(state["verified"])
            self.assertNotIn("复核完成", view.render(dict(model=state), 108, 32, color=False))
        self.assertEqual(model(dict(RECEIPT, status="running"))["status"], "本次未完成")
        self.assertEqual(model(dict(RECEIPT, status="check", agrees=False))["status"], "需检查差异")

    def test_no_old_receipt_masquerading_as_todays(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(terminal, "machines", return_value=[]), \
                patch.object(terminal, "clock_status", return_value=[]):
            cache = Path(tmp)
            (cache/"reviews").mkdir()
            (cache/"reviews/2026-12-28.json").write_text(json.dumps(RECEIPT))
            (cache/"intraday.json").write_text("{")
            for day in ("2026-12-28", "2026-12-29"):
                folder = cache/"days"/day
                folder.mkdir(parents=True)
                (folder/"published").touch()
                snapshot = terminal.snapshot(cache, NOW)
                self.assertIn("定时器状态不可用", snapshot["alarm"])
                self.assertIn("快照不完整", snapshot["alarm"])
                self.assertEqual(snapshot["model"]["verified"], day == "2026-12-28")
            self.assertEqual(snapshot["model"]["status"], "等待复核")

    def test_terminal_filters_and_stale_marks(self):
        market = dict(name="沪深", mark=20.0, quote_time="09:33:00", pnl=13.50,
                      reason="正常\n\033[2J提示", stock="样本", status="观察")
        def render(seconds):
            now = (NOW+timedelta(seconds=seconds)).strftime("%F %T")
            state = dict(now=now, intraday=dict(markets=[market], phase="盘中跟踪", day="2026-12-29",
                                                updated=now))
            return view.render(state, 100, 32, color=False)
        self.assertIn("毛浮盈亏 +13.50", render(0))
        self.assertNotIn("\033", render(0))
        self.assertNotIn("毛浮盈亏 +13.50", render(171))
        self.assertIn("行情过期", render(171))

    def test_screen_size_and_node_clock_skew(self):
        state = dict(now=NOW.strftime("%F %T"), nodes=[dict(name="B", online=True,
                     updated=(NOW+timedelta(seconds=1)).isoformat())],
                     timers=terminal.parse_timers(TIMER))
        for width in (26, 44, 60, 80, 112):
            for height in (5, 15, 32):
                lines = view.render(state, width, height, color=False).splitlines()
                self.assertLessEqual(len(lines), height)
                self.assertTrue(all(view._cells(line) < width for line in lines))
        full = view.render(state, 112, 32, color=False)
        self.assertIn("B  训练  在线", full)
        self.assertIn("下次触发  12-29 09:33:25", full)

    def test_gui_launch_is_independent_and_singleton(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(terminal, "CACHE", Path(tmp)), \
                patch.object(terminal.subprocess, "run") as run, patch.object(terminal.shutil, "which", return_value=True):
            with patch.object(terminal, "scheduled", return_value=False):
                terminal.launch("--scheduled")
                run.assert_not_called()
            terminal.launch("--show")
            self.assertEqual(run.call_args.args[0][0], "gnome-terminal")
            self.assertEqual(run.call_args.args[0][-1], "--screen")
            with (Path(tmp)/"terminal.lock").open("a") as lock:
                terminal.fcntl.flock(lock, terminal.fcntl.LOCK_EX)
                terminal.launch("--show")
                self.assertEqual(run.call_args.args[0][-1], "windowactivate")


if __name__ == "__main__":
    unittest.main()
