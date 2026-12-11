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

## Arquitectura y flujo de una conversación

El recorrido implementado es: **webhook de Kapso → `inbound_messages` en Postgres →
`WorkerPool` / `TurnRunner` / `PreGate` → grafo y herramientas → confirmación →
`OutboundSender` / Kapso**. La persistencia de entrada hace que la recepción sea rápida,
deduplicable y recuperable; el trabajo lento ocurre después, fuera de la petición HTTP.

Orden recomendado para conocer el código:

1. `api/routers/kapso_webhook_router.py` valida la firma y recibe el webhook.
2. `api/services/kapso_webhook_ingestion_service.py` extrae mensajes y los inserta mediante
   `api/db_services/inbound_message_db_service.py`; `api/repositories/inbound_message_repository.py`
   implementa el claim ordenado y la idempotencia en Postgres.
3. `api/turns/worker_pool.py` reclama trabajo y `api/turns/turn_runner.py` coordina cada turno.
   `api/turns/pre_gate.py` aplica autorización, límites, comandos y transcripción antes del grafo.
4. `api/agent_graph/graph_builder.py` y `api/agent_graph/nodes.py` ejecutan el flujo; las
   herramientas de `api/ordering/tools/` consultan el catálogo y el carrito.
5. `api/ordering/confirmation/service.py` persiste propuestas, revalida el carrito y solo
   ejecuta el pedido tras una confirmación explícita.
6. `api/turns/outbound_sender.py` renderiza la respuesta y `api/channels/whatsapp/kapso_client.py`
   la envía a través de Kapso. El ensamblaje completo está en `api/main.py`.

`api/turns/placeholder_turn_handler.py` es un helper legado no conectado al flujo actual.

## Webhook de WhatsApp (Meta vía Kapso)

`POST /webhooks/kapso` recibe los eventos de Meta que Kapso reenvía (webhook de tipo `meta`).

Flujo: verificar firma → insertar en `inbound_messages` → responder 200 (Kapso exige menos de 10 s y reintenta a los 10 s y a los 40 s). `WorkerPool` procesa después los mensajes persistidos.

- **Firma:** `X-Webhook-Signature` (HMAC-SHA256 en hex sobre el body crudo, clave `KAPSO_WEBHOOK_SECRET`). Sin secret configurado responde 503 (falla cerrado); firma mala, 401.
- **Idempotencia:** por `(source, external_id)` en Postgres; para mensajes de Meta, `external_id` es el id del evento (`wamid`).
- **Concurrencia:** varios workers reclaman filas de Postgres; el repositorio evita procesar simultáneamente mensajes del mismo usuario y permite paralelismo entre usuarios.
- **Dónde agregar lógica:** `api/turns/pre_gate.py`, `api/agent_graph/` o `api/ordering/tools/`, según si la regla es previa al grafo, de conversación o de negocio.
- **Durabilidad:** la cola y la deduplicación viven en Postgres; los mensajes atascados se reencolan y los intentos agotados quedan como fallidos.

### Resumen para onboarding

La petición HTTP solo verifica y persiste. Luego un worker reclama el mensaje, el pre-gate
resuelve autenticación y casos rápidos, y el grafo carga contexto y usa las herramientas de
ordenamiento. Una propuesta de pedido se guarda con expiración, hash y total; la confirmación
vuelve a comprobar esos datos antes de ejecutar. Finalmente, el sender convierte la salida
agnóstica del canal en mensajes de WhatsApp y los entrega mediante Kapso.

Prueba local:

```bash
BODY='{"object":"whatsapp_business_account","entry":[{"changes":[{"field":"messages","value":{"metadata":{"phone_number_id":"1"},"messages":[{"id":"wamid.1","from":"57300","type":"text","text":{"body":"hola"}}]}}]}]}'
SIG=$(printf '%s' "$BODY" | openssl dgst -sha256 -hmac "$KAPSO_WEBHOOK_SECRET" -hex | sed 's/^.* //')
curl -i localhost:8000/webhooks/kapso -H "X-Webhook-Signature: $SIG" -H "X-Idempotency-Key: k1" -d "$BODY"
```

## Trazas locales en Langfuse Cloud

Configura `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY` y `LANGFUSE_HOST` en `.env`. Con las
credenciales completas, cada turno que llega al grafo de LangGraph se envía a Langfuse; la traza
reutiliza el `X-Trace-Id` del webhook y agrupa sesiones por un identificador seudónimo derivado
del ID interno del usuario. El número de WhatsApp no se usa como ID de usuario.

Antes de la demo, usa una conversación de prueba: las trazas incluyen entradas y salidas del
modelo y de las herramientas. La máscara actual oculta teléfonos, correos, tokens, números de
tarjeta y parámetros OAuth que detecta. Correos o direcciones escritos en texto libre pueden no
coincidir con esos patrones, así que evita datos reales en el recorrido mostrado.
