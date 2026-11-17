# Production dashboard: Vite build served by Caddy, which also terminates TLS and proxies /api.
FROM node:20-bookworm-slim AS build

WORKDIR /src

COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci

COPY frontend/ ./
RUN npm run build

FROM caddy:2.8-alpine

COPY --from=build /src/dist /srv
COPY deploy/Caddyfile /etc/caddy/Caddyfile
