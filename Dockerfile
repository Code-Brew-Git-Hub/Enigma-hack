FROM node:22-bookworm-slim AS web-build
WORKDIR /build/web
COPY web/package.json web/package-lock.json ./
RUN npm ci
COPY web/ ./
RUN npm run build

FROM python:3.12-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1
WORKDIR /srv/enigma
COPY backend/pyproject.toml backend/container-constraints.txt ./
COPY backend/app/ ./app/
RUN python -m pip install --no-cache-dir --constraint container-constraints.txt .
COPY --from=web-build /build/web/dist /srv/enigma/web
ENV ENIGMA_WEB_ROOT=/srv/enigma/web
RUN mkdir -p /srv/enigma/state && chown 10001:10001 /srv/enigma/state
USER 10001:10001
EXPOSE 8000
CMD ["python", "-m", "uvicorn", "app.container:app", "--host", "0.0.0.0", "--port", "8000"]
