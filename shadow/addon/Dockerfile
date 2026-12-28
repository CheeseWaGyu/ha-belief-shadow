# Belief Shadow (phantom) add-on image.
#
# Stage 1 bundles the Node consumer shim (app/consumer/shim.mjs) together with
# the vendored @varco/client sources (vendor/, see vendor/VENDOR.md) using
# esbuild. Nothing is fetched from a registry for @varco/client itself; the
# only registry packages are @noble/* (pinned in app/consumer/package.json)
# and esbuild (build-time only).
# Stage 2 is node:22-alpine + python3: Node runs the bundled shim as a child
# process of the Python inference app (app/belief/, JSONL over stdio).
#
# BUILD_FROM is declared before the first FROM because the Supervisor passes
# it as a build arg; it is intentionally unused (node:22-alpine is multi-arch
# and covers amd64/aarch64), same as the varco bridge add-on.
ARG BUILD_FROM

FROM node:22-alpine AS build
WORKDIR /build
COPY vendor ./vendor
COPY app/consumer ./app/consumer
WORKDIR /build/app/consumer
RUN npm install --no-audit --no-fund \
    && node build.mjs \
    && node --check dist/shim.mjs

FROM node:22-alpine
RUN apk add --no-cache python3
WORKDIR /app
ENV BELIEF_DATA_DIR=/data \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1
# app/ contains consumer/ (shim source) and belief/ (Python inference).
COPY app/ ./
# The bundled shim from stage 1 replaces any dist/ that came with the source.
COPY --from=build /build/app/consumer/dist ./consumer/dist
COPY run.sh /run.sh
RUN chmod +x /run.sh
CMD ["/run.sh"]
