# 只将本目录作为 build context，禁止把项目配置、凭据或源码复制进镜像。
FROM python:3.13-slim@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7

ARG RUFF_VERSION=0.17.6

# 安装发生在构建阶段；Worker 运行阶段保持 --network none。
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates git ripgrep \
    && rm -rf /var/lib/apt/lists/* \
    && python -m pip install --no-cache-dir --only-binary=:all: --no-deps \
        --index-url https://pypi.org/simple "ruff==${RUFF_VERSION}" \
    && git config --system --add safe.directory '/workspace/*' \
    && { python --version; git --version; rg --version; ruff --version; \
         dpkg-query -W git ripgrep ca-certificates; } > /opt/sa-toolchain.txt

# Windows bind mount 的所有者可能与容器 UID 不同。
# safe.directory 仅信任 SA 挂载任务 clone 的 /workspace 子目录，不设置全局 *。
# 不沿用 Windows 索引的未跟踪文件缓存，避免只读 bind mount 的兼容性提示。
# 与当前 Windows 宿主的 checkout 策略一致，避免 CRLF 被 Linux Git 当作修改。
# 项目的 .gitattributes / 仓库本地 Git 配置仍有更高优先级。
RUN git config --system core.untrackedCache false \
    && git config --system core.autocrlf true

# 检查缓存放入临时盘，支持只读源码和只读根文件系统。
ENV HOME=/tmp \
    TMPDIR=/tmp \
    XDG_CACHE_HOME=/tmp/.cache \
    RUFF_CACHE_DIR=/tmp/ruff-cache \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /tmp
USER 1000:1000
CMD ["python3", "--version"]
