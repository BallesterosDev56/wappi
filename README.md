# Wappi API

API del proyecto Wappi para el Hackathon de Rappi, construida con FastAPI.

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

## Webhook de WhatsApp (Meta vía Kapso)

`POST /webhooks/kapso` recibe los eventos de Meta que Kapso reenvía (webhook de tipo `meta`).

Flujo: verificar firma → deduplicar → encolar → responder 200 (Kapso exige menos de 10 s y reintenta a los 10 s y a los 40 s).

- **Firma:** `X-Webhook-Signature` (HMAC-SHA256 en hex sobre el body crudo, clave `KAPSO_WEBHOOK_SECRET`). Sin secret configurado responde 503 (falla cerrado); firma mala, 401.
- **Idempotencia:** por `X-Idempotency-Key` (entrega) y por id del evento (`wamid`, o `wamid`+estado), con TTL.
- **Concurrencia:** workers en segundo plano; un mismo remitente siempre cae en el mismo worker (orden garantizado), remitentes distintos van en paralelo. Cola llena → 503 con `Retry-After` para que Kapso reintente.
- **Dónde agregar lógica:** `api/services/event_handlers.py` (un handler por tipo de evento).
- **Límite conocido:** la cola y la idempotencia viven en memoria (un solo proceso, se pierden al reiniciar). Los puertos están en `api/services/ports.py` para cambiarlos por Redis o Postgres.

Prueba local:

```bash
BODY='{"object":"whatsapp_business_account","entry":[{"changes":[{"field":"messages","value":{"metadata":{"phone_number_id":"1"},"messages":[{"id":"wamid.1","from":"57300","type":"text","text":{"body":"hola"}}]}}]}]}'
SIG=$(printf '%s' "$BODY" | openssl dgst -sha256 -hmac "$KAPSO_WEBHOOK_SECRET" -hex | sed 's/^.* //')
curl -i localhost:8000/webhooks/kapso -H "X-Webhook-Signature: $SIG" -H "X-Idempotency-Key: k1" -d "$BODY"
```
