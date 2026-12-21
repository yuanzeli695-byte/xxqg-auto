# xxqg-auto R5 · 学习强国自动化控制台


[![GitHub stars](https://img.shields.io/github/stars/yuanzeli695-byte/xxqg-auto?style=flat-square)](https://github.com/yuanzeli695-byte/xxqg-auto/stargazers)
[![GitHub forks](https://img.shields.io/github/forks/yuanzeli695-byte/xxqg-auto?style=flat-square)](https://github.com/yuanzeli695-byte/xxqg-auto/network/members)
[![License](https://img.shields.io/github/license/yuanzeli695-byte/xxqg-auto?style=flat-square)](LICENSE)
![Python](https://img.shields.io/badge/Python-3.11+-3776AB?style=flat-square&logo=python&logoColor=white)
![Docker](https://img.shields.io/badge/Docker-Compose-2496ED?style=flat-square&logo=docker&logoColor=white)
![Android](https://img.shields.io/badge/Android-Experimental-3DDC84?style=flat-square&logo=android&logoColor=white)

基于 Python 的 Android 真机自动化工具。通过本地 Web 控制台检查设备、查看任务进度和日志，支持单项运行、定时执行和只补零分。

![R5 浅色控制台，显示今日积分、累计积分、下次运行、九项进度和手机截图](docs/screenshots/console-r5-light.png)

左侧显示最近一次核验的积分，右侧显示执行器上次保存的手机截图。两者的采集时间可能不同。

[竖版控制台](docs/screenshots/console-portrait.png) · [手机积分页](docs/screenshots/score-r5.png) · [真机验收记录](docs/android-checklist.md) · [朋友圈配图与文案](docs/media/wechat/) · [抖音配图与文案](docs/media/douyin/)

## 技术栈与执行流程

| 环节 | 实现 |
| --- | --- |
| 任务调度 | Docker 在本机运行服务。FastAPI 接收浏览器请求，启动 Python 执行器。 |
| 设备连接 | 执行器通过 ADB 连接已授权手机，获取截图和 UIAutomator 控件树。 |
| 页面定位 | 优先读取控件位置。需要图像定位时，Pillow 等比缩放截图，NumPy 和 SciPy 做模板匹配与色块识别。 |
| 视觉答题 | 视觉模型返回选项序号，执行器将序号映射到屏幕坐标，再通过 ADB 点击。实时对战会在点击前复核题面。 |
| 积分与日志 | 执行前后对比单项积分，结果写入 SQLite。执行器通过 JSON Lines 输出事件，FastAPI 通过 SSE 将日志推送到浏览器。 |

执行器也可脱离控制台单独运行，见[命令行用法](#命令行用法)。

## 真机实测

荣耀 70，Android 14，原生 1080 × 2400。2026 年 12 月 16 日累计 **42 分**，九项中八项得分、七项满分。结果包含分项调试、人工复核和补测，强国运动依赖真实步数。

## 功能

- **积分项目**：登录、选读文章、视听学习、每日答题、趣味答题、订阅、发表观点、本地频道、强国运动（需真实步数，不代跑）。
- **视觉识别**：用模板匹配（NCC）定位按钮与选项，通过可配置的视觉模型理解题目，支持 Qwen3-VL 或 Kedaya 的 DeepSeek Flash。
- **答题兜底**：每日答题支持单选、多选、文本填空三种形态；提交后按题号区域是否变化校验是否真正完成。
- **积分核对**：每项跑完后重新读积分页，只按该项自身增量记录，避免积分延迟串项。
- **防误操作**：识别「退出答题」弹窗并自动点「继续」；本地频道自动关闭地区切换提示；已订阅平台不重复点击。
- **手动优先**。定时任务、临时修改显示、评论与订阅默认关闭。运行会将应用截图发送至所配置的模型服务，可能计费。只读检查不调用模型，不向手机写入设置。
- **安全边界**。控制台只用于可信本机，未实现账号认证。不要对外转发。旧版构建曾可能将本地配置和调试密钥打进镜像，请从干净源码重新构建。不要分发已有私人镜像。

## 支持的设备与环境

这是跨机型适配实验版。新版已在 HONOR 70（Android 14，应用 2.75.0）以原生 1080×2400 / 480 dpi 分项实测。阅读和视听达到上限，本地频道、订阅、评论及每日答题经调试后计分。双人对战实测获得 8 分，另一轮曾无有效作答。测试包含人工复核与补测，未验证单次无人值守全流程或其他机型。请参考[真机验收表](docs/android-checklist.md)。

| 项目 | 条件 |
|---|---|
| Android | 已授权 ADB、可读取设备标识、可截图，目标应用已登录，手机解锁并保持竖屏与亮屏 |
| 显示 | 优先保持原生竖屏。宽度至少 720 像素、逻辑宽度 320–480 dp、长宽比 16:9 至 21:9 的设备按 720 像素宽等比识别，1080×2400 对应 720×1600。不满足时默认停止，只有明确允许才尝试临时调整。仅支持浅色界面 |
| 识别 | 模板尝试原尺寸及上下 5%、10%。小范围图标变化与整个页面重排是两种问题。应用改版、导航栏、特殊字体仍可能导致偏移 |
| 输入法 | 文本填空与评论需要安装并启用 [ADBKeyboard](https://github.com/senzhk/ADBKeyBoard)，结束后恢复原输入法 |
| 宿主机 | 优先 Docker。原生执行器使用 Linux 文件锁，原生 Windows 不支持。macOS 未实测 |

「可直接映射」表示尺寸与密度符合计算条件，不保证页面控件与参考布局一致。首页按应用控件标识寻找积分入口，未能唯一定位时停止。底部操作按距底边的距离定位，部分页面仍有固定位置假设。

积分页优先读取手机本地控件。仅当各项上限、项目完整性及总和校验均通过时直接采用。应用不提供完整控件时，仍可能调用配置的视觉服务。评论和订阅无法确认剩余额度时会跳过。

## 项目结构

```
xxqg-auto/
├── runner.py              无界面执行器（JSON Lines 输出，可单独用 cron 调）
├── server.py              FastAPI 控制台：REST + SSE + 定时调度
├── static/                单页前端（原生 JS，无构建）
├── tasks/                 9 个任务模块
├── templates/             模板匹配用的按钮/弹窗截图
├── tests/                 解析与回归测试
├── docs/media/            朋友圈和抖音图文素材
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

### 可选的 Kedaya 付费接口

仅在本地 config.py 将 PROVIDER 设为 kedaya。将密钥作为单行纯文本保存在项目外、只有当前用户可读的目录中，文件名为 kedaya.key。将目录绝对路径写入本地 .env 的 XXQG_SECRETS_DIR。Compose 会把该目录只读挂载到容器的 /run/xxqg。密钥目录只应包含这一个文件。原生 Python 运行时可用 XXQG_KEDAYA_KEY_FILE 指定文件。

该配置使用 deepseek-flash 的视觉接口，不会把请求转发至其他服务。请先确认密钥有对应的模型权限。定时任务可能发送截图并按量计费。启用 ALLOW_SOCIAL 会操作真实账号。发布与订阅在点击前分别记录每日次数，最多一条评论和两次订阅，即使响应不明也会保留记录。

### 1. 手机端

1. 打开开发者选项，启用 USB 调试和无线调试。
2. 安装 ADBKeyboard 并启用：

```bash
adb shell ime enable com.android.adbkeyboard/.AdbIME
```

3. 宿主机先通过 USB 或系统无线调试授权，确认设备在线。Windows/macOS 容器复用宿主 ADB 服务，Linux 使用 host 网络。若宿主服务无法从容器访问，检查 Docker 网络，避免将调试服务暴露到公网。
4. 首次使用仅连接目标手机，或在配置中填写 `DEVICE_SERIAL`。绑定后会核验设备身份。可选在 `data/addr` 保存当前无线连接地址。端口变化时先检查在线设备与已知地址，再按已绑定手机的 ADB 无线服务广播查找。核验身份后才更新地址，不扫描局域网端口。

### 2. 启动

```bash
mkdir -p shots data
docker compose up -d --build
```

Windows / macOS：

```bash
docker compose -f docker-compose.windows.yml up -d --build
```

打开 <http://127.0.0.1:8080>。

先点「检查设备」。此步骤只在内存中验证截图尺寸，不上传图片，也不启动任务。多设备、未授权或无法读取标识时请先排查。首次通过显示检查的运行会在本地保存设备标识的哈希。

| 本地配置项 | 说明 |
|---|---|
| `ALLOW_DISPLAY_CHANGE` | 默认关闭。开启后允许临时改变尺寸、密度和浅色设置。运行期间不要操作手机。系统自定义夜间模式无法可靠恢复时会拒绝执行 |
| `ALLOW_SOCIAL` | 默认关闭。开启后「全部运行」可能实际发布评论和订阅账号。控件无法确认时会停止该操作 |
| `AUTO_RUN` | 默认关闭。建议完成真机验收后再开启 |
| `MULTISCALE` | 默认开启。匹配耗时会增加，可在布局固定的设备上关闭 |

设置更改后重新创建容器。运行中断后若设置未还原，控制台会显示提醒，手动、定时和命令行任务都会暂停。重新连接原手机，点击「恢复设置」。若只恢复了部分设置，下次仅重试剩余项目，避免覆盖已经手动改过的设置。恢复记录保存在 `data/restore.json`，请勿丢弃。换机前先恢复旧机设置，然后停掉控制台，另存旧机的 data 和 shots 目录，为新手机使用独立的空目录并更新设备选择。

### 3. 不用 Docker（Linux）

```bash
pip install -r requirements.txt
python3 runner.py --tasks all     # 纯命令行
python3 server.py                  # 只起控制台
```

默认「尽量满分」会重新核对积分，逐项尝试未满分的已开启任务，排除强国运动。阅读、视听、每日答题有增量但未满分时，排队再试一次。双人对战和四人赛只按首局结算，8/10 会保留实际分数并停止重赛。以最终积分明细为准，平台可能不再给分。评论和订阅仍受开关及每日 1 条、2 个的限制。

控制台的「只补零分」只处理已开启且能明确读到零分的项目。已有分数的项目即使未满分也会跳过。读不到的项目留待核实。仍受评论和订阅开关约束，开启后可能产生真实账号操作。

## 命令行用法

```bash
# 尽量满分（默认）
python3 runner.py --tasks maximize

# 跳过所有已得分项目
python3 runner.py --tasks missing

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

本机 POST 请求需附带请求头 `X-Console: 1`。这个请求头用于阻止跨站误操作，不能替代身份认证。

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/state` | 当前状态、各项分数、最近得分 |
| POST | `/api/check` | 只读检查。加 `?restore=true` 会先恢复原设备设置 |
| POST | `/api/run` | `{"tasks":"maximize"}` 或 `{"tasks":["每日答题"]}` |
| POST | `/api/stop` | 停止当前执行 |
| GET | `/api/logs` | SSE 日志流 |
| GET | `/api/shot` | 最新手机截图 |
| GET | `/api/history` | 历史运行记录（SQLite） |
| GET | `/api/tasks` | 任务清单与分值上限 |

## 定时

启用定时后，默认每天 `00:10` 尽量满分。旧配置需将 `SCHEDULE_TASKS` 改为 `"maximize"`，保留 `"missing"` 则只补零分。尽量满分模式下，尚未核实全部开启项目满分或首局已结算时，在主档之后的 8、12、18 点同分钟补跑，可用环境变量 `XXQG_HOUR` / `XXQG_MINUTE` 调整。容器内时区固定为 `Asia/Shanghai`。

建议不要在临近午夜时启动长任务（阅读约需 28 分钟），跨过 0 点后「今日」会重置，导致分数被记到新的一天。

## 已知限制

- 「强国运动」2 分需要真实步数，无法自动化。
- 手机锁屏、息屏或低电会让任务失败。
- 无线调试端口变化时，程序先尝试已保存的地址和 ADB 发现的服务。若收不到组播，程序会向已绑定设备上次使用的内网 IP 单播查询 `_adb-tls-connect._tcp.local.`（UDP 5353）。仅尝试与绑定标识匹配的服务端口，连接后再次核对设备身份，成功后更新地址。
- 运行中断线会保留任务锁并等待最多 10 分钟。手机恢复在线且解锁后，程序重新读取当日积分，尽量满分模式继续补未满分项，其他模式只补原范围内的零分项。强制运行不会自动重做。
- 手机关闭无线调试、配对失效或网络隔离时，先在手机端恢复开关、授权和网络。如果 IP 和端口同时变化且收不到组播，需要手动连接新地址。
- 题目识别依赖视觉模型，偶尔会答错；每日答题「提交后题号未变化」偶有发生，重跑即可。
- 部分机型（尤其是厂商定制 ROM）可能限制 `wm size` 覆盖，需要改模板与坐标。

## 免责声明

本项目仅供个人学习与自动化技术研究使用。使用者应自行遵守所在平台的服务条款与相关法律法规，因使用本项目产生的任何后果由使用者自行承担。

## License

[MIT](LICENSE)
