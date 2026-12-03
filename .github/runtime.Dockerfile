# Slim Debian 13 runtime image for model build jobs in .github/workflows/release.yml.
# Omits clang/llvm/golang/cmake/dev headers (only build.Dockerfile needs those to compile
# tools and the kernel), cutting the cached image size and docker load time by ~3x.
FROM debian:trixie
RUN apt-get update && apt-get install -y --no-install-recommends \
    attr brotli ca-certificates cpio curl e2fsprogs file gawk gh git kmod lz4 \
    openjdk-21-jdk-headless openssl pcre2-utils perl python3 python3-jinja2 \
    python3-protobuf python3-pyelftools rsync secilc unzip xxd xz-utils zip zstd \
    libbrotli1 libfmt10 liblz4-1 libpcre2-8-0 libprotobuf32t64 libssl3t64 \
    libudev1 libunwind8 libusb-1.0-0 libzstd1 && rm -rf /var/lib/apt/lists/*
RUN useradd -m -u 1001 runner
ENV PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin LANG=C.UTF-8 LC_ALL=C.UTF-8
