# Both base images are pinned by digest, so that a rebuild cannot change them unnoticed; .github/dependabot.yml
# proposes newer ones. The tags name the patch version, so that a new release also counts as a new version.

# Stage 1: build the web app (React, TypeScript, Tailwind) with Vite.
FROM node:22.24.0-slim@sha256:c88745c2d38bc82ba20d2bdfdb18423b1d2b8968dbcfc6dbae140044ed14b31e AS web
WORKDIR /build/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
# Types come from the committed OpenAPI file; Vite writes to /build/app/web/dist.
RUN npm run types && npm run build

# Stage 2: the Python app, which also serves the built web app.
FROM python:3.13.18-slim@sha256:8ecf205d1da0963036b80808e1d91b2a92c6eb305ecf9e663b5b4934e33d0f1f

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PROGRAMARR_DATA_DIR=/data \
    TZ=Europe/Zurich

# FriBiDi lets Pillow lay out text with kerning (franchise posters).
RUN apt-get update \
    && apt-get install -y --no-install-recommends tzdata gosu libfribidi0 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt

COPY app ./app
COPY --from=web /build/app/web/dist ./app/web/dist
COPY docker/entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh

EXPOSE 8000
VOLUME ["/data"]
HEALTHCHECK --interval=60s --timeout=5s --start-period=20s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=4).status == 200 else 1)"

ENTRYPOINT ["/entrypoint.sh"]
CMD ["python", "-m", "app"]
