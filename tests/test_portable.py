import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch, Mock
from PIL import Image

import config
import portable
import device
import vision


class AndroidTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        cfg = patch.multiple(
            config,
            DATA_DIR=self.root,
            DEVICE_SERIAL="",
            ALLOW_DISPLAY_CHANGE=False,
            MULTISCALE=True,
            create=True,
        )
        lock = patch.object(portable, "locked", return_value=False)
        lock.start()
        self.addCleanup(lock.stop)
        cfg.start()
        self.addCleanup(cfg.stop)

    def test_read_only(self):
        import io

        buffer = io.BytesIO()
        Image.new("RGB", (1080, 2400), "white").save(buffer, "PNG")
        replies = {
            "getprop ro.serialno": "secret-device-id",
            "getprop ro.product.model": "Demo",
            "getprop ro.build.version.release": "14",
            "wm size": "Physical size: 1080x2400",
            "wm density": "Physical density: 440",
            "cmd uimode night": "Night mode: no",
            "settings get secure default_input_method": "example/.Keyboard",
            "ime list -s": config.IME_ADB,
            "pm path " + config.PKG: "package:/example",
        }

        def fake(serial, mode, *args):
            if mode == "exec-out" and args == ("screencap", "-p"):
                return buffer.getvalue()
            self.assertEqual(mode, "shell")
            return replies[" ".join(args)].encode()

        with patch.object(portable, "query", side_effect=fake):
            result = portable.inspect(["usb"])
        self.assertEqual(result["显示适配"], "需要临时调整")
        self.assertEqual(result["方向与截图"], "一致")
        self.assertNotIn("secret-device-id", str(result))
        self.assertFalse(list(self.root.iterdir()))

    def test_unauthorized(self):
        result = Mock(
            returncode=0, stdout="List of devices attached\nexample\tunauthorized\n"
        )
        with patch.object(device.subprocess, "run", return_value=result):
            with self.assertRaisesRegex(RuntimeError, "未授权"):
                device._serials()
            result.returncode = 1
            with self.assertRaisesRegex(RuntimeError, "ADB 服务"):
                device._serials()

    def test_failed_identity_not_cached(self):
        with (
            patch.object(device, "ACTIVE", True),
            patch.object(device, "SERIAL", None),
            patch.object(device, "_serial", return_value="other"),
            patch.object(portable, "identity", side_effect=RuntimeError("offline")),
        ):
            with self.assertRaises(RuntimeError):
                device.serial()
            self.assertIsNone(device.SERIAL)

    def test_partial_restore(self):
        import json

        path = self.root / "restore.json"
        path.write_text(
            json.dumps({"id": "a", "changes": {"ime": "orig/.Ime", "density": "reset"}})
        )
        current = {"ime": "orig/.Ime", "density": "240"}
        with (
            patch.object(portable, "identity", return_value="a"),
            patch.object(portable, "snapshot", return_value={"original": current}),
            patch.object(
                portable, "update", side_effect=RuntimeError("offline")
            ) as update,
        ):
            with self.assertRaises(RuntimeError):
                portable.restore("one")
            self.assertEqual(
                json.loads(path.read_text())["changes"], {"density": "reset"}
            )
            current.update(ime="user/.Ime", density="reset")
            portable.restore("one")
            update.assert_called_once_with("one", "density", "reset")
            self.assertFalse(path.exists())

    def test_multiple(self):
        for online in ([], ["one", "two"]):
            with self.assertRaises(RuntimeError):
                portable.select(online)
        config.DEVICE_SERIAL = "two"
        self.assertEqual(portable.select(["one", "two"]), "two")
        with self.assertRaises(RuntimeError):
            portable.select(["one"])

    def test_density(self):
        self.assertEqual(
            portable.parse_wm(
                "Physical density: 440\nOverride density: 240", "density"
            ),
            ("240", "240"),
        )
        self.assertEqual(
            portable.parse_wm("Physical size: 1080x2400", "size"),
            ("1080x2400", "reset"),
        )
        with self.assertRaises(RuntimeError):
            portable.parse_wm("permission denied", "size")
        self.assertIsNone(portable.scale_for(dict(size="720x1280", density="300")))
        self.assertIsNone(portable.scale_for(dict(size="1280x720", density="240")))
        self.assertIsNone(portable.scale_for(dict(size="1080x2400", density="360")))

    def test_coordinates(self):
        for w, h, d in [(720, 1280, 240), (1080, 1920, 360), (1440, 2560, 480)]:
            state = dict(size=f"{w}x{h}", density=str(d))
            with patch.object(device, "SCALE", portable.scale_for(state)):
                self.assertEqual(device._point(360, 640), (w // 2, h // 2))
                with self.assertRaises(RuntimeError):
                    device._point(720, 640)

    def test_dynamic_controls(self):
        node = '<node package="cn.xuexi.android" enabled="true" text="发布" bounds="[600,400][690,450]"/>'
        field = '<node package="cn.xuexi.android" enabled="true" class="android.widget.EditText" text="测试"/>'

        def locate(content):
            return device.control_center(
                "<hierarchy>" + content + "</hierarchy>", {"发布"}, expected_text="测试"
            )

        self.assertEqual(locate(field + node), (645, 425))
        for invalid in (
            node,
            field,
            field + node.replace("发布", "取消"),
            field + node + node.replace("400", "420"),
        ):
            with self.assertRaises(RuntimeError):
                locate(invalid)

    def test_foreground(self):
        (self.root / "device.id").write_text("a")
        with (
            patch.object(device, "ACTIVE", True),
            patch.object(device, "serial", return_value="one"),
            patch.object(portable, "identity", return_value="a"),
            patch.object(device, "activity", return_value="other"),
            patch.object(device, "sh", return_value=b"Physical size: 720x1280") as send,
        ):
            with self.assertRaises(RuntimeError):
                device.tap(1, 1)
            send.assert_called_once_with("shell", "wm", "size")

    def test_settings(self):
        old = dict(size="reset", density="reset", night="yes", ime="test/.Ime")
        state = dict(size="1080x2400", density="440", original=old.copy())

        def change(serial, name, value):
            state["original"][name] = value

        with (
            patch.object(portable, "identity", return_value="a") as identity,
            patch.object(portable, "snapshot", return_value=state),
            patch.object(portable, "update", side_effect=change) as update,
            patch.object(portable.time, "sleep"),
            patch.object(portable, "verify", return_value=1),
        ):
            with self.assertRaises(RuntimeError):
                portable.prepare("one")
            update.assert_not_called()
            config.ALLOW_DISPLAY_CHANGE = True
            portable.prepare("one")
            self.assertEqual(state["original"]["density"], "240")
            state["original"]["ime"] = "other/.Ime"
            identity.return_value = "b"
            with self.assertRaises(RuntimeError):
                portable.restore("two")
            with self.assertRaises(RuntimeError):
                portable.prepare("two")
            identity.return_value = "a"
            update.side_effect = RuntimeError("offline")
            with self.assertRaises(RuntimeError):
                portable.restore("one")
            self.assertTrue((self.root / "restore.json").exists())
            update.side_effect = change
            portable.restore("one")
            self.assertEqual(state["original"], old)
            self.assertFalse((self.root / "restore.json").exists())

    def test_ncc_reference(self):
        import numpy as np

        rng = np.random.default_rng(22)
        path = self.root / "frame.png"
        frame = rng.integers(0, 256, (31, 35), dtype=np.uint8)
        Image.fromarray(frame).save(path)
        for shape in [(3, 4), (8, 7), (31, 35)]:
            tpl = rng.integers(0, 256, shape, dtype=np.uint8)
            windows = np.lib.stride_tricks.sliding_window_view(frame, shape)
            centered = windows - windows.mean(axis=(-1, -2), keepdims=True)
            expected = (centered * (tpl - tpl.mean())).mean(axis=(-1, -2)) / (
                windows.std(axis=(-1, -2)) * tpl.std()
            )
            score, pos = vision.ncc(path, Image.fromarray(tpl))
            self.assertAlmostEqual(score, expected.max(), places=10)
            self.assertEqual(
                pos, np.unravel_index(expected.argmax(), expected.shape)[::-1]
            )
        self.assertLess(vision.ncc(path, Image.new("L", (5, 5)))[0], 0)

    def test_scaled_icons(self):
        path = self.root / "screen.png"
        templates = list(vision.LOCAL_TEMPLATE_DIR.glob("*.png"))
        self.assertEqual(len(templates), 19)
        for tpl in templates:
            with Image.open(tpl) as image:
                for ratio in (0.9, 0.95, 1, 1.05, 1.1):
                    width, height = [round(x * ratio) for x in image.size]
                    frame = Image.new("RGB", (width + 100, height + 100), "white")
                    frame.paste(
                        image.convert("RGB").resize(
                            (width, height), Image.Resampling.LANCZOS
                        ),
                        (50, 50),
                    )
                    frame.save(path)
                    hit, (x, y) = vision.find(path, tpl.name)
                    self.assertTrue(hit, (tpl.name, ratio))
                    self.assertLessEqual(abs(x + image.width / 2 - 50 - width / 2), 3)
                    self.assertLessEqual(abs(y + image.height / 2 - 50 - height / 2), 3)
                Image.new("RGB", (image.width + 100, image.height + 100), "white").save(
                    path
                )
                self.assertFalse(vision.find(path, tpl.name)[0], tpl.name)


class ExecutionTest(unittest.TestCase):
    @unittest.skipUnless(__import__("sys").platform == "linux", "Docker runner")
    def test_restore_without_cached_serial(self):
        import runner

        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(config, "DATA_DIR", Path(tmp)),
            patch.object(device, "SERIAL", None),
            patch.object(config, "DEVICE_SERIAL", ""),
            patch.object(device, "_serials", return_value=[]) as online,
            patch.object(portable, "restore") as restore,
        ):
            (Path(tmp) / "restore.json").write_text("{}")
            self.assertEqual(runner.finish_settings(0, "done")[0], 1)
            restore.assert_not_called()
            online.return_value = ["reconnected"]
            self.assertEqual(runner.finish_settings(3, "cancelled"), (3, "cancelled"))
            restore.assert_called_once_with("reconnected")

    @unittest.skipUnless(__import__("sys").platform == "linux", "Docker runner")
    def test_three_failures_after_success(self):
        import runner

        tasks = {str(i): Mock() for i in range(5)}
        with (
            patch.object(runner, "TASKS", tasks),
            patch.object(config, "API_KEY", "offline"),
            patch.object(device, "preflight", return_value=True),
            patch.object(
                runner.score, "read", side_effect=[{"today": 0}, {"today": 1}]
            ),
            patch.object(runner.score, "read_items", return_value={"a": (1, 2)}),
            patch.object(runner, "write_state"),
            patch.object(
                runner, "run_one", side_effect=[(1, True)] + [(1, False)] * 3
            ) as run,
        ):
            status, _ = runner.execute(Mock(tasks="all", force=True), Mock(), 1, {})
            self.assertEqual(status, 2)
            self.assertEqual(run.call_count, 4)
