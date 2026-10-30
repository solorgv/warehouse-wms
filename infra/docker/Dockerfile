FROM node:22-bookworm-slim AS web
WORKDIR /src
COPY package.json package-lock.json ./
COPY frontend/package.json frontend/package.json
RUN npm ci --ignore-scripts
COPY frontend frontend
COPY tools/build_wms_web.mjs tools/build_wms_web.mjs
RUN node tools/build_wms_web.mjs

FROM python:3.12-slim AS runtime
WORKDIR /srv/project
COPY backend/requirements*.txt /tmp/
RUN pip install --no-cache-dir -r /tmp/requirements-server.txt && \
    groupadd --gid 10001 application && useradd --uid 10001 --gid application --no-create-home application && \
    mkdir -p /var/lib/application && chown application:application /var/lib/application
COPY backend backend
COPY --from=web /src/build/web /srv/static
ENV PYTHONPATH=/srv/project/backend PYTHONUNBUFFERED=1 WAREHOUSE_STATIC_ROOT=/srv/static MESTO_STATIC_ROOT=/srv/static
USER application
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/api/health',timeout=3)"
CMD ["python", "-m", "app.interfaces.http.server", "--host", "0.0.0.0", "--port", "8080", "--data", "/var/lib/application", "--no-browser"]
