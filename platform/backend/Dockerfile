FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

# System deps (psycopg2-binary ships its own libpq, so build-essential isn't
# required — keep the image lean).
# postgresql-client-16 (not the Debian-default 15) is required so pg_dump's
# version matches the `postgres:16-alpine` server in docker-compose.yml —
# pg_dump refuses to dump a server newer than itself. Pulled from the
# official PGDG apt repo since Debian bookworm's own repo only ships v15.
# If docker-compose.yml's `db` image tag is ever bumped past 16, bump the
# `postgresql-client-16` package name below to match.
RUN apt-get update && apt-get install -y --no-install-recommends \
    tini curl ca-certificates gnupg \
    && install -d /usr/share/postgresql-common/pgdg \
    && curl -o /usr/share/postgresql-common/pgdg/apt.postgresql.org.asc --fail \
       https://www.postgresql.org/media/keys/ACCC4CF8.asc \
    && echo "deb [signed-by=/usr/share/postgresql-common/pgdg/apt.postgresql.org.asc] https://apt.postgresql.org/pub/repos/apt $(. /etc/os-release && echo $VERSION_CODENAME)-pgdg main" \
       > /etc/apt/sources.list.d/pgdg.list \
    && apt-get update && apt-get install -y --no-install-recommends postgresql-client-16 \
    && apt-get purge -y curl gnupg && apt-get autoremove -y \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

EXPOSE 8000
ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
