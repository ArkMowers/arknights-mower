FROM python:3.12-slim-bookworm AS base
ENV DEBIAN_FRONTEND=noninteractive PIP_DISABLE_PIP_VERSION_CHECK=1
RUN apt-get update && apt-get install -y --no-install-recommends libglib2.0-0 libzbar0 libatomic1 ca-certificates && rm -rf /var/lib/apt/lists/*

FROM base AS dependencies
COPY requirements.in requirements.txt /tmp/
COPY docker/gen_server_requirements.py /tmp/gen_server_requirements.py
COPY scripts/prune_opencv.py /tmp/prune_opencv.py
RUN python /tmp/gen_server_requirements.py /tmp/requirements.in /tmp/android-requirements.txt \
    && pip install --no-cache-dir -r /tmp/android-requirements.txt "$(grep '^onnxruntime==' /tmp/requirements.txt)" \
    && python -m pip check \
    && python /tmp/prune_opencv.py
# Strip only debug information. Keep the build tools out of the exported rootfs.
RUN apt-get update && apt-get install -y --no-install-recommends binutils \
    && find /usr/local/lib/python*/site-packages -type f \( -name '*.so' -o -name '*.so.*' \) \
        -exec sh -c 'readelf -SW "$1" | grep -Eq " \.z?debug_"' sh {} \; \
        -exec strip --strip-debug {} +

FROM base
COPY --from=dependencies /usr/local/ /usr/local/
RUN mkdir -p /mower /mower-data /bridge /host-dev /host-proc && chmod 1777 /tmp
WORKDIR /mower
