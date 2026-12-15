"""得分层：进入积分中心，读总分和各项进度。

两个优化：
- ensure_center 先看当前是否已在积分页（匹配「积分规则」模板），避免每次重启应用
- read/read_items 带缓存，同一轮里不重复调模型
"""
import json
import re
import time

import config
import device
import vision

PROMPT = (
    "这是学习强国的积分页面截图。请只输出两个数字，用英文逗号分隔，格式为 total,today：\n"
    "total = 「成长总积分」下方的大号数字\n"
    "today = 「今日已累积」后面的数字（如果没有出现就写 -1）\n"
    "不要输出任何其他文字。"
)

ITEMS_PROMPT = (
    "这是学习强国积分规则页面。请输出一个 JSON 对象，键是项目名，"
    "值是该项**当前已得分数**（页面上「x分/y分」里斜杠前面的数字）。\n"
    "可能出现的项目名：登录、我要选读文章、我要视听学习、每日答题、趣味答题、订阅、发表观点、本地频道、强国运动。\n"
    "只输出 JSON，不要解释。例如：{\"每日答题\": 5, \"订阅\": 0}"
)

_cache = {"ts": 0, "data": None, "items": None, "items_ts": 0}
CACHE_TTL = 60


def ensure_center():
    """确保停在积分中心，并且页面已加载完成。

    只看 activity 不够：WebView 页面在 activity 起来后还要几秒渲染，
    任务如果这时开始滑动就会滑到空页面上（实际踩过）。
    """
    # 答题页开了防截屏，停在那里连 probe 都截不出来；先归位再判断
    try:
        shot = device.shot("probe")
    except RuntimeError:
        device.home()
        time.sleep(2)
        shot = device.shot("probe")
    hit, _ = vision.find(shot, "积分规则.png", 0.85)
    if hit and any(name in device.activity() for name in ("CommonWebViewActivity", "Window2Activity")):
        return
    if "HomeActivity" not in device.activity():
        device.home()
    device.open_score()
    for _ in range(15):
        time.sleep(1)
        shot = device.shot("probe")
        hit, _ = vision.find(shot, "积分规则.png", 0.85)
        if hit:
            return
    raise RuntimeError("无法确认积分中心页面，停止操作")


# 兼容旧调用名
open_center = ensure_center


def _parse_center(xml):
    """只使用完整的积分中心控件树，忽略不完整的加载帧。"""
    from xml.etree import ElementTree
    start = xml.index("<hierarchy")
    end = xml.rindex("</hierarchy>") + len("</hierarchy>")
    root = ElementTree.fromstring(xml[start:end])
    values = [(n.get("text") or n.get("content-desc") or "").replace(" ", "")
              for n in root.iter("node") if n.get("package") == config.PKG]
    values = [v for v in values if v]
    index = values.index("成长总积分")
    total = int(values[index + 1])
    today = next(int(m[1]) for v in values if (m := re.fullmatch(r"今日已累积(\d+)积分", v)))
    items = {}
    name = None
    for v in values[index:]:
        if v.removeprefix("我要") in config.CAPS:
            name = v.removeprefix("我要")
        elif name and (match := re.fullmatch(r"(\d+)分/(\d+)分", v)):
            cur, cap = map(int, match.groups())
            if cap != config.CAPS[name] or cur > cap:
                raise ValueError("积分上限不匹配")
            items[name] = (cur, cap)
            name = None
    if items.keys() != config.CAPS.keys() or sum(cur for cur, cap in items.values()) != today:
        raise ValueError("积分项不完整")
    return {"total": total, "today": today, "raw": f"{total},{today}"}, items


def _local_center():
    if not any(key in device.activity() for key in ("Window2Activity", "CommonWebViewActivity")):
        return None
    for attempt in range(3):
        try:
            xml = device.sh("exec-out", "uiautomator", "dump", "/dev/tty", timeout=15, retry=0)
            data, items = _parse_center(xml.decode(errors="ignore"))
            break
        except Exception:
            if attempt == 2:
                return None
            time.sleep(.6)
    _cache.update(ts=time.time(), data=data, items=items, items_ts=time.time())
    return data, items


def read(force=False) -> dict:
    """返回 {"total": int|None, "today": int|None, "raw": str}。"""
    if not force and time.time() - _cache["ts"] < CACHE_TTL and _cache["data"]:
        return _cache["data"]
    try:
        local = _local_center()
        if local is None:
            ensure_center()
            local = _local_center()
        if local:
            return local[0]
        shot = device.wait_stable("score")
        if not vision.find(shot, "积分规则.png", 0.85)[0]:
            raise RuntimeError("页面变化，无法核分")
        raw = vision.ask(shot, PROMPT, model=vision.MODEL_SMART)
        nums = re.findall(r"-?\d+", raw)
        data = {"total": None, "today": None, "raw": raw}
        if len(nums) >= 2:
            data["total"] = int(nums[0])
            data["today"] = int(nums[1])
        _cache.update(ts=time.time(), data=data)
        return data
    except Exception as exc:
        return {"total": None, "today": None, "error": str(exc)}


def _parse_json(raw: str) -> dict:
    text = raw.strip()
    if "```" in text:
        text = text.split("```")[1].replace("json", "", 1)
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end < 0:
        return {}
    try:
        return json.loads(text[start:end + 1])
    except Exception:
        return {}


def read_items(force=False) -> dict:
    """滚动读取各项「当前/上限」，返回 {"每日答题": (5, 5), ...}。

    只接受白名单里的项目名；同一项在多张截图里出现时取当前分更大的那组，
    避免后一张图的脏数据覆盖前面的正确值。
    """
    if not force and time.time() - _cache["items_ts"] < CACHE_TTL and _cache["items"]:
        return _cache["items"]

    merged = {}
    try:
        local = _local_center()
        if local is None:
            ensure_center()
            local = _local_center()
        if local:
            return local[1]
        for i in range(3):
            shot = device.wait_stable(f"items{i}")
            part = _parse_json(vision.ask(shot, ITEMS_PROMPT, model=vision.MODEL_SMART))
            for key, val in part.items():
                name = key.replace("我要", "")
                if name not in config.CAPS:
                    continue
                nums = re.findall(r"\d+", str(val))
                if not nums:
                    continue
                cur = int(nums[0])
                cap = config.CAPS[name]
                pair = (min(cur, cap), cap)
                if name not in merged or pair[0] > merged[name][0]:
                    merged[name] = pair
            device.swipe(360, 900, 360, 300, 400)
            time.sleep(2)
    except Exception:
        pass

    _cache.update(items=merged, items_ts=time.time())
    return merged


def full(items: dict, name: str) -> bool:
    """判断某项是否已满。读不到时按未满处理（宁可多跑一次也不漏分）。"""
    cur = items.get(name)
    return bool(cur) and cur[0] >= cur[1]


def delta(before: dict, after: dict, name: str) -> int:
    """两次 items 快照之间某项涨了多少分。"""
    a = before.get(name, (0, 0))[0]
    b = after.get(name, (0, 0))[0]
    return b - a
