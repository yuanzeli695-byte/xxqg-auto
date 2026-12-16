import datetime
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import config
import vision
from tasks import reserve_action


class LocalConfigTest(unittest.TestCase):
    def test_action_limits(self):
        with (
            tempfile.TemporaryDirectory() as folder,
            patch.object(config, "DATA_DIR", Path(folder)),
        ):
            reserve_action("comment", 1)
            with self.assertRaises(RuntimeError):
                reserve_action("comment", 1)
            reserve_action("subscribe", 2)
            reserve_action("subscribe", 2)
            with self.assertRaises(RuntimeError):
                reserve_action("subscribe", 2)

    def test_vision_without_network(self):
        response = MagicMock()
        response.__enter__.return_value.read.return_value = (
            b'{"choices":[{"message":{"content":"6"}}]}'
        )
        with (
            patch.object(config, "PROVIDER", "kedaya", create=True),
            patch.object(config, "MODEL_CHAIN", ["deepseek-flash"]),
            patch.object(vision, "URL", "https://kedaya.ai/v1/chat/completions"),
            patch.object(vision, "API_KEY", "offline"),
            patch.object(vision.urllib.request, "build_opener") as opener,
        ):
            opener.return_value.open.return_value = response
            self.assertEqual(
                vision.ask(vision.LOCAL_TEMPLATE_DIR / "A.png", "test"), "6"
            )
            req = opener.return_value.open.call_args.args[0]
            data = json.loads(req.data)
            self.assertEqual(data["model"], "deepseek-flash")
            self.assertEqual(data["thinking"]["type"], "disabled")
            self.assertEqual(data["messages"][0]["content"], "test")
            self.assertEqual(data["messages"][1]["content"][0]["type"], "image_url")
            opener.return_value.open.assert_called_once()

    @unittest.skipUnless(__import__("sys").platform == "linux", "Linux server")
    def test_complete_day_is_skipped(self):
        import server

        with (
            tempfile.TemporaryDirectory() as folder,
            patch.object(config, "DATA_DIR", Path(folder)),
            patch.object(
                server,
                "api_tasks",
                return_value=[{"name": "登录"}, {"name": "趣味答题"}],
            ),
        ):
            current = datetime.date.today().isoformat()
            path = Path(folder) / "coverage.json"
            self.assertFalse(server._covered_today(current))
            path.write_text(
                json.dumps(
                    dict(date=current, items={"登录": [1, 1], "趣味答题": [8, 10]})
                )
            )
            self.assertTrue(server._covered_today(current))
            self.assertFalse(server._covered_today("2000-01-01"))
