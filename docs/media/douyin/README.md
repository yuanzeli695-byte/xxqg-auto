# 抖音图文 · xxqg-auto R5

[纯文本文案](caption.txt) · [返回项目首页](../../../README.md)

## 配图

控制台 | 技术栈与执行流程 | 积分核验与补跑
--- | --- | ---
[![图 1](01-console.png)](01-console.png) | [![图 2](02-architecture.png)](02-architecture.png) | [![图 3](03-verification.png)](03-verification.png)

## 文案

学习强国自动化控制台｜xxqg-auto R5

用 Python 写的 Android 真机自动化工具，支持 Docker 本地部署。

浏览器提交任务，FastAPI 启动 Python 执行器。执行器通过 ADB 连接手机，用 UIAutomator 读取页面控件。

遇到没有控件信息的按钮，Pillow 负责缩放截图，NumPy 和 SciPy 通过模板匹配或色块识别定位。答题时，视觉模型返回选项序号，程序再通过 ADB 点击对应位置。

执行前后对比单项积分。结果存入 SQLite，日志通过 SSE 实时推送到浏览器。「只补零分」模式只运行确认是 0 分的项目。

荣耀 70，Android 14，原生 1080×2400。单日实测 42 分，包含人工复核和补测。

GitHub · yuanzeli695-byte/xxqg-auto
MIT License

#Python #Android自动化 #计算机视觉 #开源项目
