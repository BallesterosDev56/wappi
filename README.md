# Wappi

Pide en Rappi desde WhatsApp, por chat o por llamada de voz.

Wappi es un agente conversacional que busca productos, arma el carrito y confirma el pedido en tu cuenta Rappi, sin salir de WhatsApp. Proyecto para el Hackathon de Rappi.

**Landing:** [wappi-landing-tau.vercel.app](https://wappi-landing-tau.vercel.app)

## Stack

Python 3.12 · FastAPI · LangGraph · PostgreSQL · WhatsApp (Kapso o Meta) · OpenAI y Groq · Deepgram · Langfuse

## Inicio rápido

Requisitos: [uv](https://docs.astral.sh/uv/) y Docker.

```bash
cp .env.example .env        # completa las claves que vayas a usar
docker compose up --build   # API en http://localhost:8000
curl -i localhost:8000/health
```

Tests y linter:

```bash
uv sync
uv run pytest
uv run ruff check .
```

## Cómo funciona

```
WhatsApp → webhook → Postgres → worker → agente → confirmación → respuesta
```

1. **Recibe.** El webhook valida la firma, guarda el mensaje en Postgres y responde al instante.
2. **Procesa.** Un worker toma el mensaje. Los mensajes de un mismo usuario van en orden y los de distintos usuarios van en paralelo.
3. **Decide.** Un filtro previo revisa el acceso y los límites, y transcribe las notas de voz. Después el agente busca productos y arma el carrito.
4. **Confirma.** Antes de pedir, muestra el total exacto y espera una confirmación explícita. Si algo cambió o la propuesta expiró, vuelve a preguntar.
5. **Responde.** El resultado se envía a WhatsApp con texto, botones e imágenes.

## Estructura

| Carpeta | Qué hay |
| --- | --- |
| `api/routers` | Endpoints HTTP: salud, webhooks y login de Rappi |
| `api/turns` | Cola de mensajes, workers y filtro previo |
| `api/agent_graph` | Agente conversacional (LangGraph) |
| `api/ordering` | Herramientas de catálogo y carrito, y confirmación del pedido |
| `api/channels` | Clientes de WhatsApp (Kapso y Meta) |
| `api/voice` | Llamadas de voz en tiempo real |
| `api/auth` | Conexión segura con la cuenta Rappi |
| `alembic` | Migraciones de la base de datos |

El ensamblaje completo está en `api/main.py`.

## Configuración

Todas las variables están explicadas en [`.env.example`](.env.example). Las importantes:

| Variable | Para qué |
| --- | --- |
| `ALLOWED_WA_IDS` | Números de WhatsApp que pueden usar el bot |
| `WHATSAPP_PROVIDER` | `kapso` o `meta` |
| `ORDER_MODE` | `dry_run` simula, `handoff` deja pagar en Rappi y `live` cobra de verdad |
| `LANGFUSE_*` | Trazas opcionales de cada conversación |

## Seguridad

- Por defecto no se hace ningún pedido real (`ORDER_MODE=dry_run`).
- El bot solo responde a los números autorizados.
- Nunca se piden ni se guardan datos de tarjeta. El pago siempre pasa por enlaces oficiales de Rappi.
- Los tokens de Rappi se guardan cifrados.
- Las trazas ocultan teléfonos, correos, tokens y tarjetas. Aun así, usa datos de prueba en las demos.
