FROM mcr.microsoft.com/playwright/python:v1.49.0-noble

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PORT=5050

# Ensure curl, CA certs, and Linux fonts are available for SAU scraping, Buffer CDN upload, and PIL cards
RUN apt-get update && apt-get install -y --no-install-recommends \
    curl \
    ca-certificates \
    fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
RUN pip install --upgrade pip && pip install --no-cache-dir -r requirements.txt

COPY . .

# Create default writable data directories (overridden by Railway Volume when DATA_DIR=/data)
RUN mkdir -p /app/downloads /app/output /app/uploads/papers /app/uploads/support

EXPOSE 5050

# Single worker with 4 threads keeps SQLite safe and prevents duplicate background sau.int/Instagram sync threads
CMD ["sh", "-c", "gunicorn --workers 1 --threads 4 --timeout 120 --access-logfile - --error-logfile - --bind 0.0.0.0:${PORT:-5050} web_app:app"]
