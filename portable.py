"""Android 设备检查和临时设置。只在持有运行锁时写入恢复记录。"""

import hashlib
import io
import json
import re
import subprocess
import time

from PIL import Image
import config


# 执行器在任务期间安装检查函数。离线时跨过各任务的普通异常处理，回到核分入口。
on_transport_error = None


def query(serial, *args):
    readonly = args[:2] in (
        ("shell", "getprop"),
        ("shell", "dumpsys"),
        ("shell", "pm"),
        ("shell", "settings"),
        ("exec-out", "screencap"),
    ) or args == ("shell", "cmd", "uimode", "night") or (args[:2] == ("shell", "wm") and len(args) == 3)
    for attempt in range(2):
        try:
            result = subprocess.run(
                ["adb", "-s", serial, *args], capture_output=True, timeout=12
            )
            break
        except subprocess.TimeoutExpired:
            if on_transport_error:
                on_transport_error(serial)
            if not readonly or attempt:
                raise RuntimeError("设备查询超时，请检查无线连接") from None
            time.sleep(0.6)
    if result.returncode:
        if on_transport_error:
            on_transport_error(serial)
        raise RuntimeError("设备查询失败，请检查调试授权和连接")
    return result.stdout


def identity(serial):
    value = query(serial, "shell", "getprop", "ro.serialno").strip()
    if value.lower() in (b"", b"unknown", b"null"):
        raise RuntimeError("无法验证设备身份，已停止")
    return hashlib.sha256(value).hexdigest()


def select(online):
    target = getattr(config, "DEVICE_SERIAL", "").strip()
    if target and target in online:
        return target
    if not target and len(online) == 1:
        return online[0]
    bound = config.DATA_DIR / "device.id"
    if online and bound.is_file() and (not target or ":" in target):
        saved = bound.read_text().strip()
        matches = [addr for addr in online if identity(addr) == saved]
        if len(matches) == 1:
            return matches[0]
        # 同一个 Wi-Fi 连接可同时以 IP:端口和 mDNS 服务名称出现。
        direct = [addr for addr in matches if ":" in addr]
        if len(direct) == 1 and all(
            addr == direct[0] or "._adb-tls-connect._tcp" in addr for addr in matches
        ):
            return direct[0]
    if target:
        raise RuntimeError("指定设备未在线或无法唯一确认")
    raise RuntimeError("请仅连接一台已授权设备，或在配置中指定 DEVICE_SERIAL")


def parse_wm(text, key):
    pattern = r"\d+x\d+" if key == "size" else r"\d+"
    fields = dict(
        re.findall(
            r"(?m)^(Physical|Override) " + key + r": (" + pattern + r")\s*$", text
        )
    )
    if "Physical" not in fields:
        raise RuntimeError("无法读取屏幕参数 " + key)
    return fields.get("Override", fields["Physical"]), fields.get("Override", "reset")


def snapshot(serial):
    def shell(*args):
        return query(serial, "shell", *args).decode(errors="replace").strip()

    size, size0 = parse_wm(shell("wm", "size"), "size")
    dpi, dpi0 = parse_wm(shell("wm", "density"), "density")
    mode = shell("cmd", "uimode", "night").split()[-1:]
    night = mode[0] if mode and mode[0] in ("yes", "no", "auto") else "unknown"
    ime = shell("settings", "get", "secure", "default_input_method")
    if not re.fullmatch(r"[\w.$]+/[\w.$]+", ime):
        raise RuntimeError("无法确认当前输入法")
    return dict(
        size=size,
        density=dpi,
        original=dict(size=size0, density=dpi0, night=night, ime=ime),
    )


def scale_for(state):
    w, h = map(int, state["size"].split("x"))
    dpi = int(state["density"])
    # 手机竖屏宽度 320–480 dp，比例 16:9 到 21:9。等比缩放，保留整张长屏。
    if (
        w >= 720
        and 16 * w <= 9 * h <= 21 * w
        and dpi > 0
        and 320 * dpi <= w * 160 <= 480 * dpi
    ):
        return w / 720
    return None


def viewport(state):
    scale = scale_for(state)
    if not scale:
        raise RuntimeError("不支持当前屏幕比例或显示密度")
    width, height = map(int, state["size"].split("x"))
    return scale, round(height / scale), (width, height), int(state["density"])


def screenshot_size(serial):
    with Image.open(io.BytesIO(query(serial, "exec-out", "screencap", "-p"))) as im:
        im.load()
        return "%dx%d" % im.size


def locked(serial):
    state = query(serial, "shell", "dumpsys", "window", "policy").decode(
        errors="ignore"
    )
    return bool(
        re.search(
            r"\b(?:mShowingLockscreen|isStatusBarKeyguard|showing|mKeyguardShowing)=true\b",
            state,
        )
    )


def inspect(online):
    serial = select(online)
    key = identity(serial)

    def shell(*args):
        return query(serial, "shell", *args).decode(errors="replace").strip()

    state = snapshot(serial)
    pending = config.DATA_DIR / "restore.json"
    bound = config.DATA_DIR / "device.id"
    return {
        "设备": shell("getprop", "ro.product.model")
        + " · Android "
        + shell("getprop", "ro.build.version.release"),
        "锁屏": "请先解锁" if locked(serial) else "未检测到锁屏标志",
        "绑定": ("匹配" if bound.read_text() == key else "不匹配，禁止运行")
        if bound.exists()
        else "首次运行时绑定",
        "屏幕": state["size"] + " / " + state["density"] + " dpi",
        "显示适配": "可直接映射" if scale_for(state) else "需要临时调整",
        "识别画面": f"720×{viewport(state)[1]}（等比）"
        if scale_for(state)
        else "需调整",
        "方向与截图": "一致"
        if screenshot_size(serial) == state["size"]
        else "不一致，请切换竖屏",
        "主题": "浅色" if state["original"]["night"] == "no" else "需要检查浅色模式",
        "应用": "已安装"
        if shell("pm", "path", config.PKG).startswith("package:")
        else "未找到",
        "中文输入": "可用"
        if config.IME_ADB in shell("ime", "list", "-s").splitlines()
        else "未启用 ADBKeyboard",
        "设置恢复": "上次中断，请先恢复" if pending.exists() else "无待恢复记录",
    }


def update(serial, name, value):
    allowed = {
        "ime": r"[\w.$]+/[\w.$]+",
        "size": r"reset|\d+x\d+",
        "density": r"reset|\d+",
        "night": r"auto|no|yes",
    }
    if not re.fullmatch(allowed[name], value):
        raise RuntimeError("设置参数无效")
    if name == "ime":
        args = ("ime", "set", value)
    elif name == "night":
        args = ("cmd", "uimode", "night", value)
    else:
        args = ("wm", name, value)
    query(serial, "shell", *args)


def restore(serial):
    path = config.DATA_DIR / "restore.json"
    if not path.exists():
        return
    data = json.loads(path.read_text())
    if identity(serial) != data["id"]:
        raise RuntimeError("恢复记录属于另一设备")
    failed = []
    for name in ("ime", "night", "size", "density"):
        if name not in data["changes"]:
            continue
        old = data["changes"][name]
        try:
            if identity(serial) != data["id"]:
                raise RuntimeError("设备变化")
            if snapshot(serial)["original"][name] == old:
                continue
            update(serial, name, old)
            if snapshot(serial)["original"][name] != old:
                failed.append(name)
        except Exception:
            failed.append(name)
    if failed:
        # 已恢复的设置不再重复写入，以免用户后续手动更改被覆盖。
        data["changes"] = {k: data["changes"][k] for k in failed}
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data))
        tmp.replace(path)
        raise RuntimeError("恢复未完成，记录已保留：" + ", ".join(failed))
    path.unlink()


def prepare(serial):
    key = identity(serial)
    bound = config.DATA_DIR / "device.id"
    if bound.exists() and bound.read_text() != key:
        raise RuntimeError("设备与首次绑定不一致")
    if (config.DATA_DIR / "restore.json").exists():
        raise RuntimeError("请先恢复上次运行的手机设置")
    if locked(serial):
        raise RuntimeError("请先手动解锁手机")
    state = snapshot(serial)
    original = state["original"]
    changes = {}
    if not scale_for(state):
        changes.update(size="720x1280", density="240")
    if original["night"] != "no":
        changes["night"] = "no"
    if original["night"] == "unknown" or (
        changes and not getattr(config, "ALLOW_DISPLAY_CHANGE", False)
    ):
        raise RuntimeError("请使用浅色模式和兼容尺寸，或显式允许临时调整显示")
    if not bound.exists():
        bound.write_text(key)
    saved = {name: original[name] for name in changes}
    saved["ime"] = original["ime"]
    path = config.DATA_DIR / "restore.json"
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"id": key, "changes": saved}))
    tmp.replace(path)
    for name, value in changes.items():
        if identity(serial) != key:
            raise RuntimeError("设备已变更")
        update(serial, name, value)
    if changes:
        time.sleep(2)
    return verify(serial)


def verify(serial):
    if identity(serial) != (config.DATA_DIR / "device.id").read_text():
        raise RuntimeError("设备身份发生变化")
    state = snapshot(serial)
    scale = scale_for(state)
    if (
        not scale
        or state["original"]["night"] != "no"
        or screenshot_size(serial) != state["size"]
    ):
        raise RuntimeError("屏幕尺寸、方向、密度或主题校验失败")
    return viewport(state)
