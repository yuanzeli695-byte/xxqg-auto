FROM ubuntu:24.04

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONUNBUFFERED=1 \
    TZ=Asia/Shanghai \
    XXQG_MAA_DIR=/app/MaaXuexi \
    XXQG_DATA=/app/data \
    XXQG_SHOTS=/shots \
    XXQG_ADDR=/app/data/addr \
    PATH=/opt/venv/bin:$PATH

# 选 Ubuntu 24.04 而不是 Debian bookworm，因为 MaaXuexi 需要 GLIBC_2.38（bookworm 只有 2.36）。
# 容器内访问不了 archive.ubuntu.com（宿主走 TUN 代理，容器绕不过去），换阿里云源。
# 用 http 而不是 https：基础镜像没有 ca-certificates，TLS 校验必然失败；
# apt 的 InRelease 有 GPG 签名，完整性不受影响。
RUN sed -i 's|http://archive.ubuntu.com|http://mirrors.aliyun.com|g; s|http://security.ubuntu.com|http://mirrors.aliyun.com|g' \
        /etc/apt/sources.list.d/ubuntu.sources 2>/dev/null; \
    apt-get update \
    && apt-get install -y --no-install-recommends \
        python3 python3-venv python3-pip adb curl tzdata libgl1 libglib2.0-0 ca-certificates \
        libatomic1 libdbus-1-3 libpipewire-0.3-0 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

RUN python3 -m venv /opt/venv
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY config.example.py config.py
COPY device.py portable.py runner.py vision.py score.py server.py maa.py ./
COPY tasks/*.py tasks/
COPY static/index.html static/
COPY templates/*.png templates/

EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --retries=3 \
    CMD curl -fs http://127.0.0.1:8080/api/state || exit 1

CMD ["python", "server.py"]
