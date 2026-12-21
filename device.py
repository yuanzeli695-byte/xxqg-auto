"""ADB 设备层：连接、截图、点击、滑动、页面状态、预检。

关键可靠性设计：
- sh() 失败会自动清空缓存的序列号并重连，避免断线后全线崩溃
- wait_stable 只比对屏幕中部，避免状态栏时钟/视频动画导致永不静止
"""
import hashlib
import subprocess
import time
from pathlib import Path

import config

SHOT_DIR = config.SHOT_DIR
SHOT_DIR.mkdir(exist_ok=True)
PKG = config.PKG


def _serials() -> list[str]:
    for attempt in range(2):
        try:
            result = subprocess.run(
                ["adb", "devices"], capture_output=True, text=True, timeout=8,
            )
            if result.returncode:
                raise RuntimeError("无法访问 ADB 服务，请检查宿主机连接")
            out = result.stdout
            break
        except subprocess.TimeoutExpired:
            if attempt:
                raise RuntimeError("读取 ADB 设备列表超时") from None
            time.sleep(.5)
    rows = [line.split() for line in out.splitlines()[1:] if "\t" in line]
    online = [row[0] for row in rows if len(row) > 1 and row[1] == "device"]
    if not online and any("unauthorized" in row for row in rows):
        raise RuntimeError("手机尚未授权，请解锁并确认 USB 调试授权")
    return online


ADDR_FILE = config.ADDR_FILE


def _endpoint(value):
    from ipaddress import IPv4Address
    try:
        host, port = value.strip().rsplit(":", 1)
        host = IPv4Address(host)
        if host.is_unspecified or host.is_multicast or not port.isdecimal() or not 0 < int(port) < 65536:
            return None
        return f"{host}:{int(port)}"
    except ValueError:
        return None


def _announcements():
    try:
        proc = subprocess.run(["adb", "mdns", "services"], capture_output=True,
                              text=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return []
    result = []
    for line in proc.stdout.splitlines():
        cols = line.split()
        if len(cols) != 3 or cols[1].rstrip(".") != "_adb-tls-connect._tcp":
            continue
        endpoint = _endpoint(cols[2])
        if endpoint:
            result.append((cols[0], endpoint))
    return result


def _direct_addresses(saved, binding):
    """跨网段收不到组播时，仅向已绑定手机的上次地址查询 DNS-SD。"""
    import socket
    from ipaddress import IPv4Address

    if not saved or not binding or not _endpoint(saved):
        return []
    host = saved.split(":")[0]
    ip = IPv4Address(host)
    if not ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved:
        return []
    try:
        import dns.exception
        import dns.message
        import dns.rdatatype
    except ImportError:
        return []
    query = dns.message.make_query("_adb-tls-connect._tcp.local.", "PTR", id=0, flags=0)
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.settimeout(1.5)
            sock.connect((host, 5353))
            sock.send(query.to_wire())
            reply = dns.message.from_wire(sock.recv(8192))
    except (OSError, dns.exception.DNSException, ValueError):
        return []
    if not reply.flags & dns.flags.QR or reply.rcode():
        return []
    service = query.question[0].name
    instances = {r.target for rr in reply.answer if rr.name == service and rr.ttl
                 and rr.rdtype == dns.rdatatype.PTR for r in rr}
    result = []
    # 部分手机同时保留旧端口和带 (2) 等后缀的新记录。优先尝试后面的记录。
    for rr in reversed(reply.answer + reply.additional):
        if not rr.ttl or rr.rdtype != dns.rdatatype.SRV or rr.name not in instances:
            continue
        if rr.name.parent() != service:
            continue
        label = rr.name.labels[0]
        serial, sep, suffix = label[4:].rpartition(b"-")
        if not label.startswith(b"adb-") or not sep or not suffix or hashlib.sha256(serial).hexdigest() != binding:
            continue
        for record in rr:
            if record.port and record.target.labels != (b"",):
                result.append(f"{host}:{record.port}")
    return list(dict.fromkeys(result))[:4]


def _addresses(saved, binding):
    candidates = []
    for name, addr in _announcements():
        # Android 广播的服务名称仅用于筛选。连接成功后仍需核对设备标识。
        serial = name.removeprefix("adb-").rsplit("-",1)[0]
        same_id = name.startswith("adb-") and hashlib.sha256(serial.encode()).hexdigest() == binding
        if same_id or (saved and addr.split(":")[0] == saved.split(":")[0]):
            candidates.append(addr)
    return list(dict.fromkeys(candidates))[:3]


class Disconnected(BaseException):
    """只由执行器接收，防止页面识别的 except Exception 吞掉断线。"""


def check_transport(target):
    if not target:
        return
    try:
        if target in _serials():
            return
    except (OSError, RuntimeError):
        pass
    raise Disconnected()


def wireless_status():
    bound = config.DATA_DIR / "device.id"
    if not bound.is_file():
        return "尚未绑定设备"
    saved = _endpoint(ADDR_FILE.read_text()) if ADDR_FILE.exists() else None
    binding = bound.read_text().strip()
    if _addresses(saved, binding) or _direct_addresses(saved, binding):
        return "发现候选调试端口，连接时校验手机身份"
    return "未发现匹配的调试服务，请检查无线调试开关与 Wi-Fi"


def _serial(*, remember=True):
    import portable
    try:
        return _connect(remember)
    except (OSError, RuntimeError):
        if not portable.on_transport_error or not (config.DATA_DIR / "device.id").exists():
            raise
        try:
            online = _serials()
        except (OSError, RuntimeError):
            online = []
        if online:
            raise
        raise Disconnected() from None


def _connect(remember):
    import portable
    selected = getattr(config, "DEVICE_SERIAL", "").strip()
    bound_file = config.DATA_DIR / "device.id"
    binding = bound_file.read_text().strip() if bound_file.exists() else ""
    saved = _endpoint(ADDR_FILE.read_text().strip()) if ADDR_FILE.is_file() else None
    configured = _endpoint(selected)
    if selected and not configured:
        usb = portable.select(_serials())
        if binding and portable.identity(usb) != binding:
            raise RuntimeError("指定设备与已绑定设备不一致")
        return usb

    def accepted(online):
        if not online:
            return None
        try:
            target = portable.select(online)
        except RuntimeError:
            if selected and selected not in online:
                return None
            raise
        if binding and portable.identity(target) != binding:
            raise RuntimeError("在线设备与绑定手机不一致，停止连接")
        if remember and binding and _endpoint(target) and target != saved:
            tmp = ADDR_FILE.with_name(ADDR_FILE.name+".tmp")
            tmp.write_text(target)
            tmp.replace(ADDR_FILE)
        return target

    target = accepted(_serials())
    if target:
        return target
    primary = configured or saved
    if not primary and not binding:
        raise RuntimeError("首次连接请先通过 USB 或无线调试授权")
    tried = set()
    for step in range(3):
        if step:
            if not binding:
                break
            time.sleep(step)
            target = accepted(_serials())
            if target:
                return target
        candidates = list(dict.fromkeys([primary, saved if binding else None])) if not step else _addresses(primary,binding)
        if step == 2:
            candidates = _direct_addresses(saved or primary, binding) + candidates
        for addr in candidates:
            if not addr or addr in tried:
                continue
            tried.add(addr)
            try:
                subprocess.run(["adb","connect",addr], capture_output=True,timeout=6)
            except subprocess.TimeoutExpired:
                pass
            online = _serials()
            if not binding and addr not in online:
                continue
            target = accepted(online)
            if target:
                return target
    raise RuntimeError("未能连接绑定手机，请确认无线调试已开启、网络相同并核对当前端口")


SERIAL = None


def reset():
    global SERIAL
    SERIAL = None


SCALE = 1.0
HEIGHT = 1280
PHYSICAL = (720, 1280)
DPI = 240


def from_bottom(distance):
    return HEIGHT - distance


def configure_viewport(view):
    global SCALE, HEIGHT, PHYSICAL, DPI
    SCALE, HEIGHT, PHYSICAL, DPI = view
    config.TEMPLATE_DENSITY = DPI / (240 * SCALE)



ACTIVE = False


def serial() -> str:
    global SERIAL
    if SERIAL is None:
        candidate = _serial()
        if ACTIVE:
            import portable
            if portable.identity(candidate) != (config.DATA_DIR / "device.id").read_text():
                raise RuntimeError("设备身份变化，停止操作")
        SERIAL = candidate
    return SERIAL


def sh(*args, timeout=30, retry=2) -> bytes:
    """执行 adb 命令。失败时清空序列号缓存、重连、再试。

    无线 adb 在信号差的时候单条命令能卡满超时，只给一次重连机会
    不够用（实测 swipe/wm size 会连续超时），这里留两次。
    """
    try:
        if ACTIVE and (args[0] == "exec-out" or args[1] in ("input", "am", "monkey", "wm", "uiautomator")):
            import portable
            if portable.identity(serial()) != (config.DATA_DIR / "device.id").read_text():
                raise RuntimeError("设备已变更")
        result = subprocess.run(
            ["adb", "-s", serial(), *map(str, args)],
            capture_output=True, timeout=timeout,
        )
        if result.returncode != 0:
            raise RuntimeError(result.stderr.decode("utf-8", "ignore").strip()[:120])
        return result.stdout
    except (subprocess.TimeoutExpired, RuntimeError):
        import portable
        if portable.on_transport_error:
            portable.on_transport_error(SERIAL)
        if retry <= 0:
            raise
        reset()
        if args[:2] in (("shell", "input"), ("shell", "am")):
            raise
        time.sleep(1)
        return sh(*args, timeout=timeout, retry=retry - 1)


def shot(name="shot") -> Path:
    """截图。Doze 边缘或网络抖动时 screencap 会传回半张 PNG，
    直接交给 PIL 会抛 image file is truncated，这里校验后重试。"""
    from PIL import Image

    path = SHOT_DIR / f"{name}.png"
    last = None
    for _ in range(3):
        path.write_bytes(sh("exec-out", "screencap", "-p"))
        try:
            with Image.open(path) as im:
                im.load()
                if ACTIVE:
                    if im.size != PHYSICAL:
                        raise RuntimeError("截图尺寸变化")
                    if SCALE != 1:
                        im.resize((720, HEIGHT), Image.Resampling.LANCZOS).save(path)
            return path
        except Exception as exc:
            last = exc
            time.sleep(0.8)
    raise RuntimeError(f"截图失败：{last}")


def _point(x, y):
    if not 0 <= x < 720 or not 0 <= y < HEIGHT:
        raise RuntimeError("坐标越界")
    return min(round(x * SCALE), PHYSICAL[0]-1), min(round(y * SCALE), PHYSICAL[1]-1)


def _guard():
    import portable
    if not ACTIVE:
        raise RuntimeError("尚未通过设备检查")
    # 在同一条 ADB 连接读取身份、屏幕和前台，避免每次触摸连续建立多条连接。
    probe = sh("shell", "getprop ro.serialno; wm size; wm density; dumpsys window | grep mCurrentFocus")
    lines = probe.decode(errors="ignore").splitlines()
    if not lines or hashlib.sha256(lines[0].strip().encode()).hexdigest() != (config.DATA_DIR/"device.id").read_text():
        raise RuntimeError("设备身份变化，停止操作")
    state = "\n".join(lines[1:])
    size, _ = portable.parse_wm(state,"size")
    density, _ = portable.parse_wm(state,"density")
    if size != f"{PHYSICAL[0]}x{PHYSICAL[1]}" or int(density) != DPI:
        raise RuntimeError("屏幕尺寸已改变，停止点击")
    if not any("mCurrentFocus" in row and PKG + "/" in row for row in lines):
        raise RuntimeError("目标应用不在前台，停止点击")


def control_center(xml, labels, row=None, expected_text=None, resource=None):
    """只接受目标应用内唯一可见且启用的控件。"""
    import re
    from xml.etree import ElementTree
    end = xml.rfind("</hierarchy>")
    if end < 0 or "<hierarchy" not in xml:
        raise RuntimeError("无法读取页面控件")
    root = ElementTree.fromstring(xml[xml.index("<hierarchy"):end+12])
    matches = set()
    has_text = expected_text is None
    for node in root.iter("node"):
        if node.get("package") != PKG or node.get("enabled") != "true":
            continue
        if node.get("text") == expected_text and "EditText" in node.get("class", ""):
            has_text = True
        if resource is not None:
            if (node.get("resource-id") != PKG + ":id/" + resource
                    or node.get("clickable") != "true"):
                continue
        elif not any(node.get(k, "").replace(" ", "") in labels for k in ("text", "content-desc")):
            continue
        bounds = re.fullmatch(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", node.get("bounds", ""))
        if not bounds:
            continue
        left,t,r,b = (int(v) / SCALE for v in bounds.groups())
        if 0 <= left < r <= 720.001 and 0 <= t < b <= PHYSICAL[1] / SCALE + .001 and (row is None or t <= row <= b):
            matches.add(((left+r)/2, (t+b)/2))
    if len(matches) != 1 or not has_text:
        raise RuntimeError("控件或内容无法唯一确认，停止点击")
    return matches.pop()


def open_score():
    """首页积分入口按控件标识定位，长屏不使用旧机型的坐标。"""
    _guard()
    if "HomeActivity" not in activity():
        raise RuntimeError("请先回到应用首页")
    xml = sh("exec-out", "uiautomator", "dump", "/dev/tty", timeout=15, retry=0)
    x, y = control_center(xml.decode(errors="replace"), set(), resource="ll_comm_head_score")
    if y >= HEIGHT * .25 or "HomeActivity" not in activity():
        raise RuntimeError("首页积分入口位置异常")
    tap(x, y)


def focus_comment():
    """输入法切换后仅点按本应用内唯一空白评论框。"""
    import re
    from xml.etree import ElementTree
    _guard()
    xml = sh("exec-out", "uiautomator", "dump", "/dev/tty", timeout=15, retry=0).decode(errors="ignore")
    root = ElementTree.fromstring(xml[xml.index("<hierarchy"):xml.rindex("</hierarchy>")+12])
    fields = [n for n in root.iter("node") if "EditText" in n.get("class","")
              and n.get("package")==PKG and n.get("enabled")=="true"]
    if len(fields)!=1 or fields[0].get("text", "") not in ("", "好观点将会被优先展示"):
        raise RuntimeError("无法确认空白评论框，停止输入")
    left, top, right, bottom = map(int, re.findall(r"\d+",fields[0].get("bounds","")))
    tap((left+right)/(2*SCALE),(top+bottom)/(2*SCALE))


def tap_control(labels, row=None, expected_text=None):
    _guard()
    xml = sh("exec-out", "uiautomator", "dump", "/dev/tty", timeout=15, retry=0)
    point = control_center(xml.decode(errors="replace"), labels, row, expected_text)
    if labels.intersection({"发布", "订阅", "+订阅"}):
        from tasks import reserve_action
        if not getattr(config, "ALLOW_SOCIAL", False):
            raise RuntimeError("评论和订阅未开启")
        if "发布" in labels:
            reserve_action("comment", 1)
        else:
            reserve_action("subscribe", 2)
    tap(*point)


def tap(x, y):
    _guard()
    sh("shell", "input", "tap", *_point(x, y))


def swipe(x1, y1, x2, y2, ms=400):
    _guard()
    sh("shell", "input", "swipe", *_point(x1, y1), *_point(x2, y2), int(ms))


def key(code):
    sh("shell", "input", "keyevent", code)


def back_to_feed():
    """返回指令可能已送达。超时后只核验原设备与首页，不再发第二次返回。"""
    try:
        key(4)
    except subprocess.TimeoutExpired:
        ensure_resolution()
        focus = activity()
        if PKG + "/" not in focus or "HomeActivity" not in focus:
            raise RuntimeError("返回超时且未确认首页，停止本项并重新核分") from None
        print("    返回响应超时，已核实回到首页，继续")


def activity() -> str:
    out = sh("shell", "dumpsys", "window").decode("utf-8", "ignore")
    for line in out.splitlines():
        if "mCurrentFocus" in line:
            return line.strip()
    return ""


def _region_hash(png: Path) -> str:
    """只取屏幕中部做指纹：状态栏时钟和视频画面不会造成干扰。"""
    from PIL import Image
    im = Image.open(png).convert("L").crop((80, 200, 640, 1100)).resize((140, 225))
    return hashlib.md5(im.tobytes()).hexdigest()


def wait_stable(name="stable", max_wait=12, interval=1.0) -> Path:
    """连续两帧中部区域一致才返回。

    必须走 shot()，不能自己调 screencap——防截屏页面会返回 0 字节，
    直接交给 _region_hash 就是 UnidentifiedImageError。
    """
    prev = None
    path = SHOT_DIR / f"{name}.png"
    for _ in range(max_wait):
        path = shot(name)
        digest = _region_hash(path)
        if digest == prev:
            return path
        prev = digest
        time.sleep(interval)
    return path


def screen_on() -> bool:
    # 只认 mWakefulness：AOD 息屏显示下「Display Power: state=ON」也是真的，
    # 按那个判断会误以为已经醒了，后面 home() 就拉不起应用
    out = sh("shell", "dumpsys", "power").decode("utf-8", "ignore")
    return "mWakefulness=Awake" in out


def wake():
    """从息屏 / Doze 里唤醒。

    Doze 状态下第一次 keyevent 往往只是点亮 AOD，要连发几次才算真醒。
    """
    for _ in range(4):
        if screen_on():
            break
        sh("shell", "input", "keyevent", "KEYCODE_WAKEUP")
        time.sleep(1.2)
    import portable
    if portable.locked(serial()):
        raise RuntimeError("请先手动解锁手机")
    time.sleep(0.5)


def home():
    """最强力归位：杀进程重开，回到首页。

    应用有页面恢复机制，force-stop 后可能落回上次的 WebView 页面，
    所以再用返回键退几层兜底。
    """
    for _ in range(2):
        wake()          # Doze 里 monkey 拉不起应用，每次重试前先醒一次
        sh("shell", "am", "force-stop", PKG)
        time.sleep(1.5)
        sh("shell", "monkey", "-p", PKG, "1", timeout=20)
        for _ in range(10):
            if "HomeActivity" in activity():
                return
            time.sleep(1)
        for _ in range(6):
            key(4)                       # 返回，退出恢复出来的页面栈
            time.sleep(0.8)
            if "HomeActivity" in activity():
                return
    raise RuntimeError("无法回到学习强国首页")


def launch() -> bool:
    """把应用拉到前台，不杀进程。MaaXuexi 开始任务前需要应用在前台。"""
    sh("shell", "monkey", "-p", PKG, "1", timeout=20)
    for _ in range(10):
        if "HomeActivity" in activity():
            return True
        time.sleep(1)
    return False


def text(content: str, switch_ime: bool = True):
    """通过 ADBKeyboard 广播中文文本。先确认输入法确实可用，避免静默失败。

    switch_ime=False 用于「刚切过输入法」的场景：切换 IME 会让输入框失焦，
    广播发出去没人接收，必须让调用方自己重新点一次输入框再发。
    """
    if switch_ime:
        set_ime("adb")
    ime_list = sh("shell", "ime", "list", "-s").decode("utf-8", "ignore")
    if config.IME_ADB not in ime_list:
        raise RuntimeError("ADBKeyboard 未启用，无法输入中文")
    _guard()
    sh("shell", "am", "broadcast", "-a", "ADB_INPUT_TEXT", "--es", "msg", content)


def set_ime(which: str = "adb"):
    import json
    import portable
    _guard()
    saved = json.loads((config.DATA_DIR / "restore.json").read_text())
    target = config.IME_ADB if which == "adb" else saved["changes"]["ime"]
    portable.update(serial(), "ime", target)
    if portable.snapshot(serial())["original"]["ime"] != target:
        raise RuntimeError("输入法切换失败")


def preflight(verbose=True):
    import portable
    global ACTIVE
    ACTIVE = False
    reset()
    current = serial()
    if not portable.query(current, "shell", "pm", "path", PKG).startswith(b"package:"):
        raise RuntimeError("未找到目标应用")
    configure_viewport(portable.prepare(current))
    ACTIVE = True
    if _endpoint(current) and (not ADDR_FILE.exists() or ADDR_FILE.read_text() != current):
        ADDR_FILE.write_text(current)
    home()
    ensure_resolution()
    return True


def ensure_resolution():
    import portable
    if not ACTIVE or portable.verify(serial()) != (SCALE, HEIGHT, PHYSICAL, DPI):
        raise RuntimeError("屏幕配置已变化")
    return False


def battery_level():
    """解析失败返回 None（未知），不要当成低电量。"""
    try:
        out = sh("shell", "dumpsys", "battery").decode("utf-8", "ignore")
        for line in out.splitlines():
            if "level:" in line:
                return int(line.split(":")[1].strip())
    except Exception:
        pass
    return None
