"""断线时只允许重新核分，不能重放可能已送达的点击。"""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import config
import device
import portable


@unittest.skipUnless(sys.platform == "linux", "Docker runner")
class RecoveryTest(unittest.TestCase):
    def setUp(self):
        import runner
        self.runner = runner
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "device.id").write_text("bound")
        self.args = SimpleNamespace(tasks="missing", force=False)
        self.conn = Mock()
        self.tasks = {"订阅": Mock(), "本地频道": Mock()}
        for ctx in (
            patch.multiple(config, DATA_DIR=self.root, API_KEY="offline",
                           CAPS={"订阅": 2, "本地频道": 1}),
            patch.multiple(device, ACTIVE=False, SERIAL="old"),
            patch.object(runner, "TASKS", self.tasks),
            patch.object(runner, "write_state"),
            patch.object(runner, "emit"),
            patch.object(runner.score, "_cache", {}),
            patch.object(device, "preflight", return_value=True),
            patch.object(device, "_serial", return_value="new"),
            patch.object(portable, "identity", return_value="bound"),
            patch.object(portable, "restore"),
            patch.object(portable, "locked", return_value=False),
        ):
            ctx.start()
            self.addCleanup(ctx.stop)

    def run_tasks(self):
        return self.runner.run_with_recovery(self.args, self.conn, 1, {})

    def test_click_arrived_before_disconnect(self):
        initial = {"订阅": (0, 2), "本地频道": (0, 1)}
        recovered = {"订阅": (1, 2), "本地频道": (0, 1)}
        final = {"订阅": (1, 2), "本地频道": (1, 1)}
        totals = [{"today": i, "total": 100 + i} for i in range(3)]
        with (
            patch.object(self.runner.score, "read", side_effect=totals),
            patch.object(self.runner.score, "read_items", side_effect=[initial, recovered, final]),
            patch.object(self.runner, "run_one", side_effect=[device.Disconnected(), (2, True)]) as run,
        ):
            self.assertEqual(self.run_tasks()[0], 0)
            self.assertEqual([c.args[0] for c in run.call_args_list], list(self.tasks.values()))
            self.assertEqual(json.loads((self.root / "coverage.json").read_text())["today"], 2)
            portable.restore.assert_called_once_with("new")
            self.assertIsNone(portable.on_transport_error)

    def test_wrong_phone_never_restores(self):
        portable.identity.return_value = "foreign"
        with patch.object(self.runner, "execute", side_effect=device.Disconnected()) as execute:
            self.assertEqual(self.run_tasks()[0], 2)
            portable.restore.assert_not_called()
            execute.assert_called_once()

    def test_no_resume_after_midnight(self):
        with (
            patch.object(self.runner, "execute", side_effect=device.Disconnected()) as execute,
            patch.object(self.runner, "now", side_effect=["2026-12-21", "2026-12-22", "2026-12-22"]),
        ):
            self.assertEqual(self.run_tasks()[0], 2)
            device._serial.assert_not_called()
            execute.assert_called_once()

    def test_no_forced_replay(self):
        self.args.force = True
        self.args.tasks = "订阅"
        with patch.object(self.runner, "execute", side_effect=device.Disconnected()) as execute:
            self.assertEqual(self.run_tasks()[0], 2)
            execute.assert_called_once()

    def test_lost_input_does_not_retry(self):
        with (
            patch.object(portable, "on_transport_error", device.check_transport),
            patch.object(device, "_serials", return_value=[]),
            patch.object(device.subprocess, "run", return_value=Mock(returncode=1, stderr=b"offline")) as adb,
        ):
            with self.assertRaises(device.Disconnected):
                device.sh("shell", "input", "tap", 100, 100)
            adb.assert_called_once()

    def test_delayed_social_points_are_not_replayed(self):
        day = self.runner.now()[:10]
        (self.root / "social-count.json").write_text(json.dumps({"date": day, "subscribe": 1}))
        items = {"订阅": (0, 2), "本地频道": (1, 1)}
        with (
            patch.object(self.runner.score, "read", return_value={"today": 1, "total": 101}),
            patch.object(self.runner.score, "read_items", return_value=items),
            patch.object(self.runner, "run_one") as run,
        ):
            result = self.runner.execute(self.args, self.conn, 1, {}, day)
            self.assertEqual(result[0], 2)
            run.assert_not_called()

    def test_stop_interrupts_wait(self):
        with (
            patch.object(self.runner, "execute", side_effect=device.Disconnected()),
            patch.object(portable, "locked", return_value=True),
            patch.object(self.runner.time, "sleep", side_effect=self.runner.Cancelled()),
        ):
            with self.assertRaises(self.runner.Cancelled):
                self.run_tasks()
            self.assertIsNone(portable.on_transport_error)

    def test_unknown_scores_stop_recovery(self):
        with (
            patch.object(self.runner.score, "read", return_value={"today": 4}),
            patch.object(self.runner.score, "read_items", return_value={"订阅": (0, 2)}),
            patch.object(self.runner, "run_one") as run,
        ):
            result = self.runner.execute(self.args, self.conn, 1, {}, self.runner.now()[:10])
            self.assertEqual(result[0], 2)
            run.assert_not_called()

    def test_maximize_resumes_partial_but_not_full(self):
        self.args.tasks = "maximize"
        self.tasks["选读文章"] = Mock()
        config.CAPS.update({"选读文章": 12, "强国运动": 2})
        items = {"订阅": (2, 2), "本地频道": (1, 1), "选读文章": (6, 12), "强国运动": (0, 2)}
        final = dict(items, 选读文章=(12, 12))
        with (
            patch.object(self.runner.score, "read", side_effect=[{"today": 9}, {"today": 15, "total": 115}]),
            patch.object(self.runner.score, "read_items", side_effect=[items, final]),
            patch.object(self.runner, "run_one", side_effect=lambda *a: (items.update(final) or 15, True)) as run,
        ):
            result = self.runner.execute(self.args, self.conn, 1, {}, self.runner.now()[:10])
            self.assertEqual(result[0], 0)
            run.assert_called_once()
            self.assertIs(run.call_args.args[0], self.tasks["选读文章"])

    def test_maximize_reports_gaps_without_duplicate_actions(self):
        self.args.tasks = "maximize"
        day = self.runner.now()[:10]
        (self.root / "social-count.json").write_text(json.dumps({"date": day, "subscribe": 2}))
        items = {"订阅": (1, 2), "本地频道": (1, 1)}
        with (
            patch.object(self.runner.score, "read", return_value={"today": 2, "total": 102}),
            patch.object(self.runner.score, "read_items", return_value=items),
            patch.object(self.runner, "run_one") as run,
        ):
            result = self.run_tasks()
            self.assertEqual(result[0], 2)
            self.assertIn("订阅 1/2", result[1])
            run.assert_not_called()

    def test_first_match_settled_not_full(self):
        self.args.tasks = "maximize"
        self.tasks["趣味答题"] = Mock()
        config.CAPS.update({"趣味答题": 10})
        items = {"订阅": (2, 2), "本地频道": (1, 1), "趣味答题": (8, 10)}
        with (
            patch.object(self.runner.score, "read", return_value={"today": 11, "total": 111}),
            patch.object(self.runner.score, "read_items", return_value=items),
            patch.object(self.runner, "run_one") as run,
        ):
            status, note = self.run_tasks()
            self.assertEqual(status, 0)
            self.assertIn("8/10", note)
            run.assert_not_called()

    def test_schedule_distinguishes_scored_and_full(self):
        import server
        day = self.runner.now()[:10]
        path = self.root / "coverage.json"
        with patch.object(server, "api_tasks", return_value=[{"name":"选读文章","cap":12}]):
            for points in [6, 12]:
                path.write_text(json.dumps({"date": day, "items": {"选读文章": [points, 12]}}))
                self.assertTrue(server._covered_today(day, "missing"))
                self.assertEqual(server._covered_today(day, "maximize"), points == 12)

    def test_retry_only_once_with_progress(self):
        self.args.tasks = "maximize"
        self.tasks["每日答题"] = Mock()
        config.CAPS["每日答题"] = 5
        for delta in (0, 1):
            items = {"订阅": (2, 2), "本地频道": (1, 1), "每日答题": (2, 5)}

            def play(task, items, before, *args):
                items["每日答题"] = (items["每日答题"][0] + delta, 5)
                return before + delta, bool(delta)

            with (
                patch.object(self.runner.score, "read", side_effect=[
                    {"today": 5}, {"today": 5 + 2 * delta, "total": 105 + 2 * delta}]),
                patch.object(self.runner.score, "read_items", return_value=items),
                patch.object(self.runner, "run_one", side_effect=play) as run,
            ):
                status, note = self.run_tasks()
                self.assertEqual(status, 2)
                self.assertIn("每日答题", note)
                self.assertEqual(run.call_count, 2 if delta else 1)

    def test_checkpoint_needs_same_day_and_matching_totals(self):
        day = self.runner.now()[:10]
        items = {"订阅": (1, 2), "本地频道": (1, 1)}
        total = {"today": 2, "total": 100}
        save = self.runner.save_coverage
        self.assertTrue(save(day, items, total))
        self.assertFalse(save("2000-01-01", items, total))
        self.assertFalse(save(day, items, {"today": 1, "total": 99}))
        self.assertFalse(save(day, {"订阅": (2, 2)}, total))
        self.assertFalse(save(day, dict(items, 订阅=(1, 1)), total))
        self.assertEqual(json.loads((self.root / "coverage.json").read_text())["total"], 100)
