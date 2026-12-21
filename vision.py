"""视觉层：多模态模型调用 + 本地模板匹配。"""
import base64
import io
import json
import socket
import time
import urllib.error
import urllib.request
from pathlib import Path

import numpy as np
from PIL import Image
from scipy.signal import fftconvolve

import config

# 容器内偶尔会解析到 IPv6 地址而 IPv6 路径不稳定，统一优先 IPv4
_orig_getaddrinfo = socket.getaddrinfo


def _ipv4_first(host, port, family=0, type=0, proto=0, flags=0):
    try:
        infos = _orig_getaddrinfo(host, port, socket.AF_INET, type, proto, flags)
        if infos:
            return infos
    except Exception:
        pass
    return _orig_getaddrinfo(host, port, family, type, proto, flags)


socket.getaddrinfo = _ipv4_first

API_KEY = config.API_KEY
MODEL_FAST = config.MODEL_FAST
MODEL_SMART = config.MODEL_SMART
URL = config.URL
TEMPLATE_DIR = config.MAA_DIR / "resource" / "image"
LOCAL_TEMPLATE_DIR = Path(__file__).parent / "templates"


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def ask(image, prompt: str, model=None, tries=3, timeout=30, quiet=False, live=False) -> str:
    """调用多模态模型，失败时按 config.MODEL_CHAIN 逐个降级。

    每次尝试换一个模型而不是原样重试：模型服务端超时（今天遇到过 VL-8B 持续超时）
    时，重试同一个模型没有意义。
    image 可以是单个路径，也可以是一组同题截图（题目原貌 + 滚动后的选项 +
    「查看提示」弹窗），模型会把它们当作同一道题一起看。
    """
    images = list(image) if isinstance(image, (list, tuple)) else [image]
    parts = []
    for path in images:
        buf = io.BytesIO()
        with Image.open(path) as img:
            pixels = img.convert("RGB")
            if live:
                pixels = pixels.crop((36, int(img.height*.24), img.width-36, img.height-40))
                pixels.thumbnail((540,960))
            pixels.save(buf, format="JPEG", quality=80)
        b64 = base64.b64encode(buf.getvalue()).decode()
        parts.append({"type": "image_url",
                      "image_url": {"url": "data:image/jpeg;base64," + b64}})
    body = json.dumps({
        "messages": [
            {"role": "system", "content": prompt},
            {"role": "user", "content": parts},
        ],
        "max_tokens": 8 if live else 300,
    }).encode()

    provider = getattr(config, "PROVIDER", "")
    endpoints = {
        "kedaya": "https://kedaya.ai/v1/chat/completions",
        "deepseek": "https://api.deepseek.com/v1/chat/completions",
    }
    uses_flash = provider in endpoints
    if uses_flash and (not API_KEY or URL != endpoints[provider]):
        raise RuntimeError(f"请检查 {provider} 密钥文件及服务地址")
    opener = urllib.request.build_opener(_NoRedirect())
    chain = ([model] if model else []) + [m for m in config.MODEL_CHAIN if m != model]
    tried, last_error = [], "未知"
    for candidate in chain[:max(1, tries)]:
        tried.append(candidate.split("/")[-1])
        payload = json.loads(body)
        payload["model"] = candidate
        if uses_flash:
            payload["thinking"] = {"type":"disabled"}
        req = urllib.request.Request(
            URL, json.dumps(payload).encode(),
            {"Authorization": f"Bearer {API_KEY}", "Content-Type": "application/json"},
        )
        for attempt in range(1 if live or uses_flash else 2):           # 网络抖动重试一次
            try:
                with opener.open(req, timeout=timeout) as resp:
                    data = json.load(resp)
                content = (data["choices"][0]["message"]["content"] or "").strip()
                if content:
                    return content
                last_error = "空响应"
                break
            except urllib.error.HTTPError as exc:
                last_error = f"HTTP {exc.code}"
                if exc.code in (401, 402, 403):
                    break                  # 凭证/余额问题，换模型也没用
                break
            except Exception as exc:
                last_error = type(exc).__name__
                if attempt == 0 and not live and not uses_flash:
                    time.sleep(1.5)

    if not quiet:
        print(f"    [模型失败] {last_error}（试过 {', '.join(tried)}）")
    return ""


def _integral(values):
    table = np.zeros((values.shape[0] + 1, values.shape[1] + 1), dtype=np.float64)
    np.cumsum(values, axis=1, out=table[1:, 1:])
    np.cumsum(table, axis=0, out=table)
    return table


def _windows(table, h, w):
    return (table[h:, w:] - table[:-h, w:]
            - table[h:, :-w] + table[:-h, :-w])


class _Frame:
    """同一次多尺度匹配只解码一次截图，不跨页面缓存。"""

    def __init__(self, screen):
        with Image.open(screen) as image:
            self.pixels = np.asarray(image.convert("L"), dtype=np.float64)
        self.sums = _integral(self.pixels)
        self.squares = _integral(self.pixels * self.pixels)

    def match(self, source):
        template = np.asarray(source.convert("L"), dtype=np.float64)
        h, w = template.shape
        if h > self.pixels.shape[0] or w > self.pixels.shape[1]:
            return -1.0, (0, 0)
        centered = template - template.mean()
        energy = np.sum(centered * centered)
        if energy == 0:
            return -1.0, (0, 0)
        total = _windows(self.sums, h, w)
        variance = _windows(self.squares, h, w) - total * total / template.size
        corr = fftconvolve(self.pixels, centered[::-1, ::-1], "valid")
        corr /= np.sqrt(np.maximum(variance, 1e-6) * energy)
        corr[variance <= 0] = 0
        row, col = np.unravel_index(np.argmax(corr), corr.shape)
        return float(corr[row, col]), (int(col), int(row))


def ncc(screen, template):
    frame = _Frame(screen)
    if isinstance(template, Image.Image):
        return frame.match(template)
    with Image.open(template) as image:
        return frame.match(image)


_MISSING_WARNED = set()


def find(screen, name, threshold=0.85):
    """整屏找模板，返回 (是否命中, (x, y))。本地模板优先。"""
    for base in (LOCAL_TEMPLATE_DIR, TEMPLATE_DIR):
        tpl = base / name
        if tpl.exists():
            frame = _Frame(screen)
            with Image.open(tpl) as image:
                score, loc = frame.match(image)
            if score >= 0.995 or not getattr(config, "MULTISCALE", False):
                return score >= threshold, loc
            # 缩放后仍以原模板中心为基准，兼容调用方的中心偏移量。
            base_score, base_loc = score, loc
            with Image.open(tpl) as source:
                w, h = source.size
                density = getattr(config, "TEMPLATE_DENSITY", 1.0)
                ratios = (0.95, 1.05, 0.90, 1.10)
                if abs(density - 1) > .02:
                    ratios = (density,) + ratios
                for ratio in ratios:
                    size = round(w * ratio), round(h * ratio)
                    candidate = source.resize(size, Image.Resampling.LANCZOS)
                    value, (x, y) = frame.match(candidate)
                    if value > score:
                        score = value
                        loc = (x + round((size[0]-w)/2), y + round((size[1]-h)/2))
                    if score >= 0.9999:
                        break
            if score >= max(threshold, 0.90):
                return True, loc
            return base_score >= threshold, base_loc
    # 模板缺失时以前静默返回未命中，调用方会白扫满 8 屏才放弃（实测浪费 2.5 分钟）
    if name not in _MISSING_WARNED:
        _MISSING_WARNED.add(name)
        print(f"    [缺模板] {name} 在两个模板目录里都不存在")
    return False, (0, 0)


def find_band(screen, name, y0, y1, threshold=0.85):
    """在 [y0, y1] 这条横向区域内找模板，坐标换算回整屏。

    积分页里「去看看」按钮出现在每个板块，整屏匹配只会返回第一个；
    限定在标题下方的区域里找，才能拿到对应板块的那个。
    """
    im = Image.open(screen)
    top, bottom = max(0, int(y0)), min(im.height, int(y1))
    if bottom <= top:
        return False, (0, 0)
    band = config.SHOT_DIR / "band.png"
    im.crop((0, top, im.width, bottom)).save(band)
    hit, (x, y) = find(band, name, threshold)
    return hit, (x, top + y)


def find_tiles(screen, min_votes=25):
    """点选填空题：跨行投票找白色词块，返回 (x 中心列表, y)。

    只统计宽度 55-135px 的白色区段，且需在 25 行以上重复出现，
    文字碎片无法满足这个条件。
    """
    im = np.asarray(Image.open(screen).convert("RGB")).astype(int)
    H, W, _ = im.shape
    votes = {}
    for y in range(500, H - 280):
        row = im[y]
        white = (row[:, 0] >= 252) & (row[:, 1] >= 252) & (row[:, 2] >= 252)
        start = None
        for x in range(40, min(620, W)):
            if white[x] and start is None:
                start = x
            elif not white[x] and start is not None:
                if 55 <= x - start <= 135:
                    key = round((start + x - 1) / 2 / 8) * 8
                    votes.setdefault(key, set()).add(y)
                start = None
    strong = sorted((c, ys) for c, ys in votes.items() if len(ys) >= min_votes)
    centers = [c for c, _ in strong]
    y_tile = int(np.median(sorted(strong[0][1]))) if strong else None
    return centers, y_tile


def find_options(screen, x=360, y0=380, y1=None):
    """挑战答题/四人赛的选项按钮：没有 A/B 字母，只有白色圆角按钮。

    做法：在屏幕中轴线上找浅灰边框（约 rgb(239,239,244)），相邻两条配成按钮。
    题目文字也会产生零星灰点，所以最后用「按钮中心间距约 109px」的节奏
    筛出最长的一条链，误检点因为不在节奏上会被丢弃。
    """
    im = np.asarray(Image.open(screen).convert("RGB")).astype(int)
    h = im.shape[0]
    if y1 is None:
        y1 = h - 130
    col = im[:, int(x)]

    borders = []
    for y in range(max(0, y0), min(h, y1)):
        r, g, b = col[y]
        if 200 <= r < 250 and abs(r - g) < 8 and abs(int(g) - int(b)) < 12:
            borders.append(y)

    cand = []
    for i in range(len(borders) - 1):
        gap = borders[i + 1] - borders[i]
        if 82 <= gap <= 92:
            cand.append((borders[i] + borders[i + 1]) // 2)

    # 去重：同一按钮可能配出多个中心
    uniq = []
    for c in sorted(cand):
        if uniq and c - uniq[-1] < 60:
            continue
        uniq.append(c)

    # 按 109px 节奏找最长链
    best, cur = [], []
    for c in uniq:
        if cur and 100 <= c - cur[-1] <= 120:
            cur.append(c)
        else:
            cur = [c]
        if len(cur) > len(best):
            best = list(cur)
    return best

def option_rows(screen):
    """跨列统计长边框，避免选项文字正好落在中轴时漏掉整行。"""
    with Image.open(screen) as image:
        band = np.asarray(image.convert("RGB"),dtype=np.int16)[380:-105,110:610]
    gray = ((band.min(axis=2)>=213) & (band.max(axis=2)<253)
            & (np.ptp(band,axis=2)<16))
    rows = np.flatnonzero(gray.mean(axis=1) > .68)
    # 新版对战选项为浅灰实心行，中间文字可能把一行分成多段。
    filled = np.flatnonzero(gray.mean(axis=1) > .33)
    blocks = [g for g in np.split(filled, np.where(np.diff(filled)>5)[0]+1)
              if 70 <= len(g) <= 155 and g[-1]-g[0] <= 160]
    if (2 <= len(blocks) <= 6
            and all(7 <= b[0]-a[-1] <= 60 for a,b in zip(blocks,blocks[1:]))
            and all((band[g[0]:g[-1],:100,0]<120).sum()>40 for g in blocks)):
        return [int((g[0]+g[-1])//2)+380 for g in blocks]
    borders = [float(group.mean()) + 380 for group in np.split(rows, np.where(np.diff(rows)>1)[0]+1)
               if 0 < len(group) <= 7]
    pairs = [(a,b) for a,b in zip(borders,borders[1:]) if 72 <= b-a <= 150]
    if not 2 <= len(pairs) <= 6:
        return []
    if any(not 7 <= c-b <= 60 for (_,b),(c,_) in zip(pairs,pairs[1:])):
        return []
    return [round((a+b)/2) for a,b in pairs]


def choice_revealed(screen):
    """对战已结算的题会出现绿色或红色整行，不再发送同题或点击剩余选项。"""
    with Image.open(screen) as image:
        rgb = np.asarray(image.convert("RGB"),dtype=np.int16)[380:-105,110:610]
    r,g,b = np.moveaxis(rgb,2,0)
    green = (g-r>35) & (g-b>35) & (g>140)
    red = (r-g>60) & (r-b>45) & (r>155)
    return bool(np.count_nonzero((green|red).mean(axis=1)>.65) >= 42)
