# Build from the repository root with docker build -f eval/Dockerfile .
FROM docker.io/library/ubuntu:24.04
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
        clang-14 llvm-14-dev clang-18 llvm-18-dev clang-20 llvm-20-dev \
        build-essential gcc-13-plugin-dev git jq ca-certificates cmake ninja-build meson autoconf automake \
        libstdc++-13-dev-i386-cross libstdc++-13-dev-arm64-cross libstdc++-13-dev-armhf-cross \
        libstdc++-13-dev-riscv64-cross libstdc++-12-dev-mips-cross libstdc++-12-dev-mipsel-cross \
        libstdc++-12-dev-mips64-cross python3 python3-venv \
    && rm -rf /var/lib/apt/lists/*
ENV PATH="/opt/ctgrep/bin:$PATH"
WORKDIR /ctgrep
COPY pyproject.toml README.md LICENSE action.yml ./
COPY src/ src/
RUN python3 -m venv /opt/ctgrep && python -m pip install --quiet . pytest pyyaml jsonschema
COPY eval/ eval/
COPY docs/report.schema.json docs/cli.md docs/
COPY docs/examples/ docs/examples/
COPY examples/mask/Makefile examples/mask/mask.c examples/mask/
COPY tests/ tests/
CMD ["eval/run_all.sh", "/out"]
