# 仅复制已核对的依赖清单，SA 运行时不连接包仓库。
FROM node:22-bookworm
WORKDIR /opt/sa
COPY package.json package-lock.json ./
RUN python3 --version && npm ci --include=dev --no-audit --no-fund \
    && test -f node_modules/expo/bin/cli && npm cache clean --force
ENV PATH="/opt/sa/node_modules/.bin:${PATH}" NODE_PATH="/opt/sa/node_modules"
USER node
