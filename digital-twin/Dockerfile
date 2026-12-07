# Eris twin: API + dashboards in one image.
# Stage 1 builds the React app (camera watch and the shell around the Bridge).
FROM node:22-slim AS web
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN npm ci
COPY web/ ./
RUN npm run build

# Stage 2: the API, which also serves the homepage, the Bridge (/twin/), the app (/app/) and /media.
FROM python:3.12-slim
WORKDIR /app
COPY backend/pyproject.toml backend/
COPY backend/eris backend/eris
RUN pip install --no-cache-dir ./backend
COPY index.html ./
COPY twin twin
COPY media media
COPY --from=web /web/dist web/dist
ENV SITE_DIR=/app MEDIA_DIR=/app/media PORT=8000
EXPOSE 8000
CMD ["sh", "-c", "uvicorn eris.api:app --host 0.0.0.0 --port ${PORT}"]