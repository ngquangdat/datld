FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 TZ=UTC
WORKDIR /app
RUN pip install --no-cache-dir "pandas>=2.1" "numpy>=1.26" "requests>=2.31" "PyYAML>=6.0"
COPY bot ./bot
COPY config ./config
RUN useradd -m bot && mkdir -p /app/data && chown bot /app/data
USER bot
# .env KHÔNG nằm trong image; docker-compose truyền vào bằng env_file
CMD ["python", "-m", "bot", "--config", "config/local.yaml", "run"]
