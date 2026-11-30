# Eris twin: API + dashboard in one image.
FROM python:3.12-slim
WORKDIR /app
COPY backend/pyproject.toml backend/
COPY backend/eris backend/eris
RUN pip install --no-cache-dir ./backend
COPY index.html ./
COPY twin twin
ENV SITE_DIR=/app PORT=8000
EXPOSE 8000
CMD ["sh", "-c", "uvicorn eris.api:app --host 0.0.0.0 --port ${PORT}"]
