# Andy_V1

Mini-Andy: an AI customer support agent for a fictional delivery app (QuickBite).

## Correr la API y los tests

Requisitos: [uv](https://docs.astral.sh/uv/) y Docker (con `docker compose`).

```bash
# Instalar dependencias (crea .venv con Python 3.12)
uv sync

# Correr los tests y el linter
uv run pytest
uv run ruff check .

# Levantar la API en http://localhost:8000
cp .env.example .env
docker compose up --build

# En otra terminal: chequeo de salud (devuelve 200 y el header X-Trace-Id)
curl -i localhost:8000/health
```
