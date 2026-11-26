# 学习强国自动任务控制台

本机 Docker 部署的网页控制台：展示每日积分进度、实时日志、手机画面，并可逐项或一键触发自动化任务。

## 结构

```
xxqg-auto/
├── runner.py      无界面执行器（JSON Lines 输出，可单独用 cron 调）
├── server.py      FastAPI 控制台：REST + SSE + 定时调度
├── static/        单页前端（原生 JS，无构建）
├── tasks/         6 个任务模块
├── config.py      凭证 / 模型 / 路径
├── data/          运行时数据：state.json、app.db、run.log、addr
└── shots/         截图
```

设计要点：`server` 与 `runner` 只通过**子进程 stdout 的 JSON Lines** 耦合，runner 可脱离控制台单独运行。

## 前置条件

0. 复制配置并填入自己的 SiliconFlow API Key：

```bash
cp config.example.py config.py
# 编辑 config.py，把 sk-REPLACE_WITH_YOUR_KEY 换成真实 Key
```

1. 手机上开启：开发者选项 → USB 调试 + 无线调试
2. 宿主机连上手机一次，之后容器复用同一把 adb 密钥：

```bash
adb connect <手机IP>:<端口>
```

把地址写进 `data/addr`（一行，如 `192.168.1.100:41803`），容器启动时会自动读取并连接。

> 无线调试的端口每次开关都会变。最省事的做法是先用 USB 跑一次 `adb tcpip 5555`，之后固定用 `<手机IP>:5555`。

3. 手机上需安装 `ADBKeyboard`（发表观点任务用它输入中文）。装好后容器里执行 `adb shell ime enable com.android.adbkeyboard/.AdbIME`。

## 启动

```bash
cd ~/Desktop/xxqg-auto
mkdir -p shots data
echo "192.168.1.100:41803" > data/addr    # 换成当前手机地址
docker compose up -d --build
```

打开 http://127.0.0.1:8080

## 不用 Docker 的跑法

```bash
python3 runner.py --tasks all          # 纯命令行
python3 server.py                       # 只起控制台
```

## 接口

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/state` | 当前状态、各项分数、最近得分 |
| POST | `/api/run` | `{"tasks":"all"}` 或 `{"tasks":["每日答题"]}` |
| POST | `/api/stop` | 停止当前执行 |
| GET | `/api/logs` | SSE 日志流 |
| GET | `/api/shot` | 最新截图 |
| GET | `/api/history` | 历史运行记录（SQLite） |
| GET | `/api/tasks` | 任务清单与分值上限 |

## 定时

默认每天 `00:10` 自动跑全部任务，可在 compose 里用 `XXQG_HOUR` / `XXQG_MINUTE` 调整。

## 已知限制

- 「强国运动」2 分需要真实步数，无法自动化
- 手机锁屏、息屏或低电会让任务失败
- 无线调试端口每次开关都会变，程序会尝试自动扫描，失败时需要手动 `adb connect`
- 题目识别依赖视觉模型，偶尔会答错；每日答题的「提交后题号未变化」偶有发生，重跑即可

## 免责声明

本项目仅供个人学习与自动化技术研究使用。使用者应自行遵守所在平台的服务条款与相关法律法规，因使用本项目产生的任何后果由使用者自行承担。
