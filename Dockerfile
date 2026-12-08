FROM python:3.12.14-slim-bookworm@sha256:392307d22300de8b5986851a12d9176dfc0fc073e65bf6523ebd7dcbeb23564e AS build
ARG TARGETARCH
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential bzip2 ca-certificates curl libbz2-dev liblzma-dev zlib1g-dev \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /tmp/build
RUN curl -fsSL --retry 2 --max-time 180 \
      https://github.com/samtools/bcftools/releases/download/1.25/bcftools-1.25.tar.bz2 -o bcftools.tar.bz2 \
    && echo 'f96e583d2315998645bb56756f1c8f230c489512db2655b0f623198ebc8a2d99  bcftools.tar.bz2' | sha256sum -c - \
    && tar -xjf bcftools.tar.bz2 \
    && cd bcftools-1.25 \
    && ./configure --prefix=/usr/local --disable-libcurl --disable-bcftools-plugins \
    && make -j2 \
    && make install
RUN case "$TARGETARCH" in \
      arm64) uv_arch=aarch64; checksum=d636d1b678e9e7f367ecb22b46bd1cabbed234d6bc3b4d96365d2b507f72f86c ;; \
      amd64) uv_arch=x86_64; checksum=fa82fd8dde8e8eefdecada6aa0889666556cfceb690d06e0c3bca49eb3070a63 ;; \
      *) exit 1 ;; \
    esac \
    && curl -fsSL --retry 2 --max-time 180 \
      "https://github.com/astral-sh/uv/releases/download/0.12.17/uv-${uv_arch}-unknown-linux-gnu.tar.gz" -o uv.tar.gz \
    && echo "$checksum  uv.tar.gz" | sha256sum -c - \
    && tar -xzf uv.tar.gz --strip-components=1 \
    && install uv /usr/local/bin/uv

FROM python:3.12.14-slim-bookworm@sha256:392307d22300de8b5986851a12d9176dfc0fc073e65bf6523ebd7dcbeb23564e
RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates curl libbz2-1.0 liblzma5 zlib1g \
    && rm -rf /var/lib/apt/lists/*
COPY --from=build /usr/local/bin/bcftools /usr/local/bin/uv /usr/local/bin/
WORKDIR /app
ENV UV_PYTHON_DOWNLOADS=never PATH="/app/.venv/bin:$PATH"
COPY .python-version pyproject.toml uv.lock ./
COPY src src
RUN uv sync --locked --no-editable && bcftools --version
COPY inputs.json alembic.ini ./
COPY migrations migrations
COPY tests tests
COPY benchmarks benchmarks
