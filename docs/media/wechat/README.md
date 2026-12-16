# 朋友圈 · xxqg-auto R5

[纯文本文案](caption.txt) · [返回项目首页](../../../README.md)

## 配图

控制台 | 技术栈与执行流程 | 积分核验与补跑 | 无线重连与源码
--- | --- | --- | ---
[![图 1](01-console.png)](01-console.png) | [![图 2](02-architecture.png)](02-architecture.png) | [![图 3](03-verification.png)](03-verification.png) | [![图 4](04-wireless.png)](04-wireless.png)

## 文案

xxqg-auto R5｜学习强国自动化控制台

基于 Python 的 Android 真机自动化工具，支持 Docker 本地部署。

FastAPI 接收任务，ADB 连接手机。UIAutomator 读取页面控件，Pillow、NumPy 和 SciPy 处理截图、定位按钮。答题时由视觉模型返回选项序号，执行器核对题面后点击。

任务结束后回到积分页核分，SQLite 保存结果，SSE 推送实时日志。

荣耀 70 分项实测，单日 42 分，包含人工复核和补测。
MIT License，源码见最后一张图。
