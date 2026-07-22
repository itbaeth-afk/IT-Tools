FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

# System deps. PyMySQL is pure-python (no build deps). default-mysql-client
# provides `mysqldump`, used by the /settings/backup-database route to stream
# a full SQL dump of the shared MySQL server.
RUN apt-get update && apt-get install -y --no-install-recommends \
    tini default-mysql-client ca-certificates \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

EXPOSE 8000
ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
