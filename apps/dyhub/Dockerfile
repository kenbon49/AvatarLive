ARG REGISTRY=
FROM ${REGISTRY}node:22-bookworm-slim AS builder

WORKDIR /app
ARG NPM_REGISTRY=https://registry.npmjs.org
COPY package.json package-lock.json ./
RUN npm ci --registry="${NPM_REGISTRY}"
COPY tsconfig.json ./
COPY src ./src
RUN npm run build

FROM ${REGISTRY}node:22-bookworm-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends chromium fonts-noto-cjk ca-certificates \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
ARG NPM_REGISTRY=https://registry.npmjs.org
COPY package.json package-lock.json ./
RUN npm ci --omit=dev --registry="${NPM_REGISTRY}"
COPY --from=builder /app/dist ./dist
COPY LICENSE ./LICENSE

ENV DYHUB_PORT=8757 \
    DYHUB_HOST=0.0.0.0 \
    DYHUB_CHROME=/usr/bin/chromium \
    NODE_ENV=production

EXPOSE 8757
CMD ["node", "dist/index.js"]
