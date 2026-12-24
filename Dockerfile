FROM python:3.12-slim-bookworm

COPY --from=ghcr.io/astral-sh/uv:0.8.15 /uv /uvx /bin/

WORKDIR /workspace

COPY pyproject.toml ./
COPY uv.lock ./
COPY alembic.ini ./
COPY packages/suresight_core/pyproject.toml packages/suresight_core/pyproject.toml
COPY packages/suresight_core/__init__.py packages/suresight_core/__init__.py
COPY packages/suresight_core/db/__init__.py packages/suresight_core/db/__init__.py
COPY packages/suresight_core/db/pools.py packages/suresight_core/db/pools.py

RUN uv sync --frozen --no-dev

COPY services ./services
COPY packages ./packages
COPY scripts/bootstrap_prod_database.py scripts/bootstrap_prod_database.py

CMD ["uv", "run", "python", "-m", "services.api"]
