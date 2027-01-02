# syntax=docker/dockerfile:1.19
FROM python:3.12-slim AS base
ENV DEBIAN_FRONTEND=noninteractive
ENV LANG=C.UTF-8
ENV PYTHONUNBUFFERED=1
ENV TZ=Asia/Shanghai

RUN apt-get update && apt-get install -y --no-install-recommends \
    adb curl jq ca-certificates tar \
    libzbar0 libglib2.0-0 libgomp1 libatomic1 tzdata \
    && ln -snf /usr/share/zoneinfo/$TZ /etc/localtime && echo $TZ > /etc/timezone \
    && rm -rf /var/lib/apt/lists/*

# 构建 webui
FROM rust:1-bookworm AS income-builder
WORKDIR /app
RUN rustup target add wasm32-unknown-unknown
COPY native/riic/Cargo.* native/riic/
COPY native/riic/src/ native/riic/src/
COPY arknights_mower/data/riic/operators.json arknights_mower/data/riic/
COPY ui/src/riic/vendor/source.json ui/src/riic/vendor/
COPY ui/src/riic/vendor/data/riic-term-evidence.json ui/src/riic/vendor/data/
RUN cargo build --manifest-path native/riic/Cargo.toml --locked --release --lib --target wasm32-unknown-unknown

FROM node:24-bookworm-slim AS ui-builder
WORKDIR /app/ui
COPY ui/package.json ui/package-lock.json ./
RUN npm ci
COPY ui/ .
COPY CHANGELOG.md /app/
COPY scripts/build_mood_runtime.mjs /app/scripts/
COPY arknights_mower/data/ /app/arknights_mower/data/
COPY arknights_mower/resources/room/ /app/arknights_mower/resources/room/
COPY native/riic/Cargo.* native/riic/rust-toolchain.toml /app/native/riic/
COPY native/riic/src/ /app/native/riic/src/
COPY --from=income-builder /app/native/riic/target/wasm32-unknown-unknown/release/mower_riic.wasm /app/native/riic/target/wasm32-unknown-unknown/release/
RUN MOWER_RIIC_ENGINE=prebuilt npm run build && node scripts/checkIncomeWasm.mjs

# 构建 Python 虚拟环境
FROM base AS python-deps
COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/
ARG HTTP_PROXY
ARG HTTPS_PROXY
ENV HTTP_PROXY=$HTTP_PROXY
ENV HTTPS_PROXY=$HTTPS_PROXY

RUN apt-get update && apt-get install -y --no-install-recommends build-essential binutils && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt requirements.in ./
COPY docker/gen_server_requirements.py ./gen_server_requirements.py
COPY scripts/prune_opencv.py ./scripts/prune_opencv.py
RUN python gen_server_requirements.py requirements.in requirements-server.txt \
    && uv venv /opt/venv --python /usr/local/bin/python3.12 \
    && uv pip install --python /opt/venv/bin/python --no-cache-dir --no-compile setuptools wheel \
    && uv pip install --python /opt/venv/bin/python --no-cache-dir --no-compile -r requirements-server.txt -c requirements.txt \
    && uv pip check --python /opt/venv/bin/python \
    && /opt/venv/bin/python scripts/prune_opencv.py \
    && find /opt/venv -type d -name '__pycache__' -prune -exec rm -rf {} + \
    && find /opt/venv -type f \( -name '*.pyc' -o -name '*.pyo' \) -delete \
    && (find /opt/venv -type f -name '*.so' -exec strip --strip-unneeded {} + || true)

# 构建运行时镜像
FROM base AS runtime
ENV PATH="/opt/venv/bin:${PATH}"
WORKDIR /app

COPY --from=python-deps \
    --exclude=**/ddddocr/common.onnx \
    --exclude=**/rapidocr/models/PP-OCRv6_det_small.onnx \
    --exclude=**/rapidocr/models/PP-OCRv6_rec_small.onnx \
    /opt/venv /opt/venv
COPY --from=ui-builder /app/ui/dist ui/dist

COPY --exclude=**/tests --exclude=**/__pycache__ arknights_mower ./arknights_mower
COPY server.py webview_ui.py manager.py ./
COPY requirements.txt requirements.in ./
COPY docker/entrypoint.sh /usr/local/bin/mower-entrypoint.sh

RUN chmod +x /usr/local/bin/mower-entrypoint.sh

HEALTHCHECK --interval=10s --timeout=3s --retries=12 \
    CMD http_status=$(curl --silent --output /dev/null --write-out '%{http_code}' --max-time 2 "http://127.0.0.1:${MOWER_PORT:-58000}/status") \
    && { [ "$http_status" = 200 ] || [ "$http_status" = 403 ]; } || exit 1
ENTRYPOINT ["mower-entrypoint.sh"]
