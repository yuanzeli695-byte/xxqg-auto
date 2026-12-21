"""集中配置：凭证、模型、路径。改这里，不要散落在各模块。"""
import os
from pathlib import Path

ROOT = Path(__file__).parent
MAA_DIR = Path(os.environ.get("XXQG_MAA_DIR", "/home/user/Desktop/MaaXuexi"))

# 运行时数据（状态、数据库、历史）
DATA_DIR = Path(os.environ.get("XXQG_DATA", ROOT / "data"))
DATA_DIR.mkdir(parents=True, exist_ok=True)
STATE_FILE = DATA_DIR / "state.json"
DB_FILE = DATA_DIR / "app.db"

# 截图：容器里映射到 /shots，宿主机默认 /tmp/xxqg
SHOT_DIR = Path(os.environ.get("XXQG_SHOTS", "/tmp/xxqg"))
SHOT_DIR.mkdir(parents=True, exist_ok=True)

ADDR_FILE = Path(os.environ.get("XXQG_ADDR", Path.home() / ".xxqg_addr"))
LOG_FILE = DATA_DIR / "run.log"
LOCK_FILE = DATA_DIR / "run.lock"

# 监听地址：Linux 用 host 网络时绑 127.0.0.1 就够；
# Windows/macOS 的 Docker Desktop 必须绑 0.0.0.0 才能通过端口映射访问
BIND_HOST = os.environ.get("XXQG_BIND", "127.0.0.1")

PROVIDER = "siliconflow"  # 可改为 kedaya 或 deepseek，使用各自的密钥文件
API_KEY = os.environ.get(
    "XXQG_API_KEY",
    "sk-REPLACE_WITH_YOUR_KEY",
)
URL = "https://api.siliconflow.cn/v1/chat/completions"

# 实测（2026-10-27）：VL-8B 持续超时不可用；VL-30B-A3B 1.5s、VL-32B 1.7s 最快
MODEL_FAST = "Qwen/Qwen3-VL-30B-A3B-Instruct"
MODEL_SMART = "Qwen/Qwen3-VL-32B-Instruct"
MODEL_MAA = "Qwen/Qwen3.6-35B-A3B"

# 模型降级链：某个模型超时/不可用时依次尝试
MODEL_CHAIN = [
    MODEL_FAST,
    MODEL_SMART,
    MODEL_MAA,
    "Qwen/Qwen3-VL-8B-Instruct",
]

if PROVIDER == "kedaya":
    key_file = Path(os.getenv("XXQG_KEDAYA_KEY_FILE", "/run/xxqg/kedaya.key"))
    API_KEY = key_file.read_text(encoding="utf-8").strip() if key_file.is_file() else ""
    URL = "https://kedaya.ai/v1/chat/completions"
    MODEL_FAST = MODEL_SMART = MODEL_MAA = "deepseek-flash"
    MODEL_CHAIN = [MODEL_FAST]
elif PROVIDER == "deepseek":
    key_file = Path(os.getenv("XXQG_DEEPSEEK_KEY_FILE", "/run/xxqg/deepseek.key"))
    API_KEY = key_file.read_text(encoding="utf-8").strip() if key_file.is_file() else ""
    URL = "https://api.deepseek.com/v1/chat/completions"
    MODEL_FAST = MODEL_SMART = MODEL_MAA = "deepseek-flash"
    MODEL_CHAIN = [MODEL_FAST]
elif PROVIDER != "siliconflow":
    raise ValueError("不支持的模型服务")

PKG = "cn.xuexi.android"
IME_ADB = "com.android.adbkeyboard/.AdbIME"

# 各项每日上限（固定值，不依赖模型识别）
CAPS = {
    "登录": 1, "选读文章": 12, "视听学习": 12, "每日答题": 5,
    "趣味答题": 10, "订阅": 2, "发表观点": 1, "本地频道": 1, "强国运动": 2,
}

# 积分项目名（用于读分校验）
ITEMS = [
    "登录", "选读文章", "视听学习", "每日答题",
    "趣味答题", "订阅", "发表观点", "本地频道", "强国运动",
]

# 调度：每天几点自动跑（本地时区）
SCHEDULE_HOUR = int(os.environ.get("XXQG_HOUR", "0"))
SCHEDULE_MINUTE = int(os.environ.get("XXQG_MINUTE", "10"))

# 首次运行先在控制台检查设备。多台在线时必须指定 ADB 序列号。
DEVICE_SERIAL = os.getenv("XXQG_SERIAL", "")
ALLOW_DISPLAY_CHANGE = False  # 同意临时调整分辨率、密度与浅色模式
ALLOW_SOCIAL = False          # 评论与订阅
AUTO_RUN = False              # 手动验证通过后再开启定时
MULTISCALE = True  # 原尺寸不够确定时尝试 ±5% 和 ±10%
SCHEDULE_TASKS = "maximize"  # 尽量满分。只补零分用 missing，兼容旧模式 all。
