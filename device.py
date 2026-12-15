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
    try:
        result = subprocess.run(
            ["adb", "devices"], capture_output=True, text=True, timeout=15,
        )
        if result.returncode:
            raise RuntimeError("无法访问 ADB 服务，请检查宿主机连接")
        out = result.stdout
    except subprocess.TimeoutExpired:
        raise RuntimeError("adb devices 超时")
    rows = [line.split() for line in out.splitlines()[1:] if "\t" in line]
    online = [row[0] for row in rows if len(row) > 1 and row[1] == "device"]
    if not online and any("unauthorized" in row for row in rows):
        raise RuntimeError("手机尚未授权，请解锁并确认 USB 调试授权")
    return online


def _serial() -> str:
    found = _serials()
    if not found and ADDR_FILE.exists():
        import re
        addr = ADDR_FILE.read_text().strip()
        if re.fullmatch(r"(?:[0-9]{1,3}\.){3}[0-9]{1,3}:[1-9][0-9]{0,4}", addr):
            subprocess.run(["adb", "connect", addr], capture_output=True, timeout=12)
            found = _serials()
    if found:
        import portable
        return portable.select(found)
    raise RuntimeError("没有可用的 adb 设备，请先 adb connect")


ADDR_FILE = config.ADDR_FILE


def remember(addr: str):
    ADDR_FILE.write_text(addr)


SCAN_RANGE = (30000, 50001)
# 接上端口后对端多久内不出声就不再把它当 adbd 候选
PROBE_TIMEOUT = 1.0
MAX_SCAN_PER_HOST = 12
# 开放端口多到这个程度的主机是端口全收的防火墙，不是手机，扫出来的结果没有意义
MAX_OPEN_PORTS = 200
# 一轮 reconnect 的总耗时上限，超了就交给预检的下一次重试
RECONNECT_BUDGET = 90


def _scan_ports(host, timeout=0.8, workers=800):
    """扫出主机上所有开放端口。

    无线调试端口每次重开都会变（实测 42153 → 41803 → 38951 → 42113），
    mDNS 又被 AP 隔离阻断，扫端口是唯一能无人值守自愈的手段。
    """
    import socket
    from concurrent.futures import ThreadPoolExecutor

    def probe(p):
        s = socket.socket()
        s.settimeout(timeout)
        try:
            return p if s.connect_ex((host, p)) == 0 else None
        except Exception:
            return None
        finally:
            s.close()

    with ThreadPoolExecutor(max_workers=workers) as ex:
        return [p for p in ex.map(probe, range(*SCAN_RANGE)) if p]


def _adb_like(host, ports, workers=64):
    """只留下连上之后马上断开或应答的端口。

    有的主机被防火墙整段 accept 下来却永不应答（实测 30253-30400 全开），
    adb connect 每个都要干等 10 秒，一轮预检能拖到 20 分钟。真 adbd 收到
    不合规的握手会立刻断开，所以用这个特征并行筛一遍，代价是无响应端口的
    超时时间，而不是每个 10 秒。
    """
    import socket
    from concurrent.futures import ThreadPoolExecutor

    def ok(p):
        s = socket.socket()
        s.settimeout(PROBE_TIMEOUT)
        try:
            s.connect((host, p))
            s.recv(1)
            return p
        except OSError:
            return None
        finally:
            s.close()

    with ThreadPoolExecutor(max_workers=workers) as ex:
        return [p for p in ex.map(ok, ports) if p]


def _mdns_candidates() -> list:
    try:
        mdns = subprocess.run(
            ["adb", "mdns", "services"], capture_output=True, text=True, timeout=10,
        ).stdout
    except Exception:
        return []
    found = []
    for line in mdns.splitlines():
        if "_adb-tls-connect._tcp" not in line:
            continue
        parts = line.split()
        for i, p in enumerate(parts):
            if p.startswith("_adb-tls-connect._tcp") and i + 1 < len(parts):
                found.append(parts[i + 1])
    return found


def _try_connect(addrs, deadline) -> bool:
    for addr in addrs:
        if time.monotonic() > deadline:
            return False
        try:
            subprocess.run(["adb", "connect", addr], capture_output=True, timeout=10)
        except subprocess.TimeoutExpired:
            # 命令超时不代表没连上，adbd 的应答可能只是慢；下面照样验证一次
            pass
        time.sleep(1.2)
        try:
            online = _serials()
        except RuntimeError:
            continue
        if not online:
            continue
        # 记真正在线的那个地址，而不是刚试过的候选：候选项里混着别的机器/失效端口，
        # 写进去下次启动就会拿着错地址去连
        net = [s for s in online if ":" in s]
        if addr in net:
            remember(addr)
        elif net:
            remember(net[0])
        return True
    return False


def reconnect() -> bool:
    """断线自愈：上次地址 → mDNS → 端口扫描。

    先试已知地址，连上了就不扫端口——扫一台主机的 2 万个端口要 20 秒左右，
    每次预检都白付这个代价。
    """
    deadline = time.monotonic() + RECONNECT_BUDGET
    known = []
    if ADDR_FILE.exists():
        known.append(ADDR_FILE.read_text().strip())
    known.extend(_mdns_candidates())
    known = [a for i, a in enumerate(known) if a and a not in known[:i]]

    if _try_connect(known, deadline):
        return True

    scanned = []
    for host in {a.rsplit(":", 1)[0] for a in known if ":" in a}:
        ports = _scan_ports(host)
        if len(ports) > MAX_OPEN_PORTS:
            continue
        for p in _adb_like(host, ports)[:MAX_SCAN_PER_HOST]:
            addr = f"{host}:{p}"
            if addr not in known:
                scanned.append(addr)
    return _try_connect(scanned, deadline)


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
    if not ACTIVE or portable.identity(serial()) != (config.DATA_DIR / "device.id").read_text():
        raise RuntimeError("尚未通过设备检查")
    size, _ = portable.parse_wm(sh("shell", "wm", "size").decode(), "size")
    density, _ = portable.parse_wm(sh("shell", "wm", "density").decode(), "density")
    if size != f"{PHYSICAL[0]}x{PHYSICAL[1]}" or int(density) != DPI:
        raise RuntimeError("屏幕尺寸已改变，停止点击")
    if PKG + "/" not in activity():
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
    tap(*control_center(xml.decode(errors="replace"), labels, row, expected_text))


def tap(x, y):
    _guard()
    sh("shell", "input", "tap", *_point(x, y))


def swipe(x1, y1, x2, y2, ms=400):
    _guard()
    sh("shell", "input", "swipe", *_point(x1, y1), *_point(x2, y2), int(ms))


def key(code):
    sh("shell", "input", "keyevent", code)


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
    reset()
    current = serial()
    if not portable.query(current, "shell", "pm", "path", PKG).startswith(b"package:"):
        raise RuntimeError("未找到目标应用")
    configure_viewport(portable.prepare(current))
    ACTIVE = True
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
