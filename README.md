# 学习强国自动任务控制台

[![GitHub stars](https://img.shields.io/github/stars/yuanzeli695-byte/xxqg-auto?style=flat-square)](https://github.com/yuanzeli695-byte/xxqg-auto/stargazers)
[![GitHub forks](https://img.shields.io/github/forks/yuanzeli695-byte/xxqg-auto?style=flat-square)](https://github.com/yuanzeli695-byte/xxqg-auto/network/members)
[![License](https://img.shields.io/github/license/yuanzeli695-byte/xxqg-auto?style=flat-square)](LICENSE)
![Python](https://img.shields.io/badge/Python-3.11+-3776AB?style=flat-square&logo=python&logoColor=white)
![Docker](https://img.shields.io/badge/Docker-Compose-2496ED?style=flat-square&logo=docker&logoColor=white)
![Android](https://img.shields.io/badge/Android-7.0+-3DDC84?style=flat-square&logo=android&logoColor=white)

通过 ADB 驱动手机，自动完成学习强国的日常积分任务。带一个本地 Web 控制台：实时查看各项进度、日志与手机画面，也可以逐项或一键触发。

代码结构上，`server` 与 `runner` 只通过**子进程 stdout 的 JSON Lines** 耦合，因此 runner 可以脱离控制台单独用 cron 运行。

## 截图

| 控制台 | 积分进度 |
|---|---|
| ![控制台](docs/screenshots/console.png) | ![积分规则](docs/screenshots/points-rules.png) |

| 每日答题（文本填空） | 积分汇总 |
|---|---|
| ![每日答题](docs/screenshots/daily-quiz.png) | ![积分页](docs/screenshots/phone-score.png) |

## 功能

- **九项任务自动化**：登录、选读文章、视听学习、每日答题、趣味答题、订阅、发表观点、本地频道、强国运动（需真实步数，不代跑）。
- **视觉识别**：用模板匹配（NCC）定位按钮与选项，用视觉大模型（Qwen3-VL）理解题目、判断题型。
- **答题兜底**：每日答题支持单选、多选、文本填空三种形态；提交后按题号区域是否变化校验是否真正完成。
- **积分核对**：每项跑完后重新读积分页，只按该项自身增量记录，避免积分延迟串项。
- **防误操作**：识别「退出答题」弹窗并自动点「继续」；本地频道自动关闭地区切换提示；已订阅平台不重复点击。
- **调度与重试**：容器内每天 00:10 自动跑，00/08/12/18 四个档位在当日未得分时补跑。

## 支持的设备与环境

| 项目 | 说明 |
|---|---|
| 手机系统 | Android 7.0 及以上，需开启「开发者选项 → USB 调试 / 无线调试」 |
| 分辨率 | 程序会把屏幕覆盖为 **720×1280**（`wm size`），模板坐标与点击位置都基于这个尺寸 |
| 实测机型 | HONOR 70（FNE-AN00，Android 14 / SDK 34），720×1280 覆盖下稳定运行 |
| 其他机型 | 理论上任何允许 `wm size` 覆盖的 Android 设备都能用；个别系统限制覆盖或强制刷新率/挖孔布局不同，可能需要重截 `templates/` 里的模板 |
| 输入法 | 需安装 [ADBKeyboard](https://github.com/senzhk/ADBKeyBoard)，用于「发表观点」输入中文 |
| 宿主机 | Windows / macOS（Docker Desktop）、Linux 均可 |
| 视觉模型 | [SiliconFlow](https://siliconflow.cn) 的 Qwen3-VL 系列，可换成任何兼容 OpenAI Chat Completions 的视觉接口 |

> Windows / macOS 的 Docker Desktop 不能用 `network_mode: host`，请使用 `docker-compose.windows.yml`。

## 项目结构

```
xxqg-auto/
├── runner.py              无界面执行器（JSON Lines 输出，可单独用 cron 调）
├── server.py              FastAPI 控制台：REST + SSE + 定时调度
├── static/                单页前端（原生 JS，无构建）
├── tasks/                 9 个任务模块
├── templates/             模板匹配用的按钮/弹窗截图
├── tests/                 解析与回归测试
├── docs/screenshots/      README 用图
├── config.example.py      配置样例（复制为 config.py 后填写）
└── data/                  运行时数据：state.json、app.db、run.log、addr（不入库）
```

## 快速开始

### 0. 准备配置

```bash
cp config.example.py config.py
# 编辑 config.py，把 sk-REPLACE_WITH_YOUR_KEY 换成自己的 SiliconFlow Key
```

### 1. 手机端

1. 打开开发者选项，启用 USB 调试和无线调试。
2. 安装 ADBKeyboard 并启用：

```bash
adb shell ime enable com.android.adbkeyboard/.AdbIME
```

3. 首次建议用 USB 连一次，容器会复用宿主机的 adb 密钥：

```bash
adb connect <手机IP>:<端口>
```

无线调试的端口每次开关都会变。可以把地址写进 `data/addr`（一行，如 `192.168.1.100:41803`），容器启动时自动读取并连接。程序连不上时也会自动扫描 30000–50000 端口重试。

> 最省事的做法：先用 USB 跑一次 `adb tcpip 5555`，之后固定用 `<手机IP>:5555`。

### 2. 启动

```bash
mkdir -p shots data
echo "192.168.1.100:41803" > data/addr    # 换成当前手机地址
docker compose up -d --build
```

Windows / macOS：

```bash
docker compose -f docker-compose.windows.yml up -d --build
```

打开 <http://127.0.0.1:8080>。

### 3. 不用 Docker

```bash
pip install -r requirements.txt
python3 runner.py --tasks all     # 纯命令行
python3 server.py                  # 只起控制台
```

## 命令行用法

```bash
# 全部任务（自动跳过当日已满项）
python3 runner.py --tasks all

# 只跑指定任务
python3 runner.py --tasks "每日答题,趣味答题"

# JSON Lines 输出，便于接入其他程序
python3 runner.py --json --tasks all

# 强制重跑（忽略「已满」判断）
python3 runner.py --force --tasks "选读文章"
```

`data/run.lock` 由 `fcntl.flock` 保护，同一时间只允许一个 runner，避免两套任务互相打断手机。

## 任务与分值

| 任务 | 上限 | 说明 |
|---|---|---|
| 登录 | 1 | 每日首次登录 |
| 选读文章 | 12 | 有效阅读/播报，按篇数与时长计分 |
| 视听学习 | 12 | 观看/收听视频音频 |
| 每日答题 | 5 | 每组每答对 1 题计 1 分，支持单选/多选/填空 |
| 趣味答题 | 10 | 挑战答题、四人赛、双人对战轮换，每日只一种题型计分 |
| 订阅 | 2 | 订阅媒体号 |
| 发表观点 | 1 | 发一条评论（用 ADBKeyboard 输入） |
| 本地频道 | 1 | 进入地区平台页即计分 |
| 强国运动 | 2 | 需真实步数，**不自动化** |

## 接口

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/state` | 当前状态、各项分数、最近得分 |
| POST | `/api/run` | `{"tasks":"all"}` 或 `{"tasks":["每日答题"]}` |
| POST | `/api/stop` | 停止当前执行 |
| GET | `/api/logs` | SSE 日志流 |
| GET | `/api/shot` | 最新手机截图 |
| GET | `/api/history` | 历史运行记录（SQLite） |
| GET | `/api/tasks` | 任务清单与分值上限 |

## 定时

默认每天 `00:10` 自动跑全部任务，可用环境变量 `XXQG_HOUR` / `XXQG_MINUTE` 调整。容器内时区固定为 `Asia/Shanghai`。

建议不要在临近午夜时启动长任务（阅读约需 28 分钟），跨过 0 点后「今日」会重置，导致分数被记到新的一天。

## 已知限制

- 「强国运动」2 分需要真实步数，无法自动化。
- 手机锁屏、息屏或低电会让任务失败。
- 无线调试端口每次开关都会变，程序会尝试自动扫描，失败时需要手动 `adb connect`。
- 题目识别依赖视觉模型，偶尔会答错；每日答题「提交后题号未变化」偶有发生，重跑即可。
- 部分机型（尤其是厂商定制 ROM）可能限制 `wm size` 覆盖，需要改模板与坐标。

## 免责声明

本项目仅供个人学习与自动化技术研究使用。使用者应自行遵守所在平台的服务条款与相关法律法规，因使用本项目产生的任何后果由使用者自行承担。

## License

[MIT](LICENSE)
