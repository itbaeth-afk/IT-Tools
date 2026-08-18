FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

# System deps. PyMySQL/psycopg2 are the two DB drivers (MySQL/Postgres).
# default-mysql-client and postgresql-client provide `mysqldump`/`mysql` and
# `pg_dump`/`psql` respectively, used by the /settings/backup-database and
# /settings/restore-database routes depending on the active DATABASE_URL.
RUN apt-get update && apt-get install -y --no-install-recommends \
    tini default-mysql-client postgresql-client ca-certificates \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

EXPOSE 8000
ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
