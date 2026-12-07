# Propuesta: bootstrap-api-skeleton

## Why

El repositorio solo tiene documentación: no existe todavía ningún código de la API. Antes de construir los endpoints de `docs/architecture.md` (adjuntos, mensajes, backfill, escalamiento) necesitamos una base ejecutable, con la estructura de carpetas, la configuración, el `trace_id` por petición y el formato de errores que todos esos endpoints van a reutilizar. Si definimos estas piezas transversales una sola vez desde el inicio, cada cambio siguiente queda pequeño y enfocado en su propia lógica.

## What Changes

- Proyecto Python 3.12 gestionado con `uv` (`pyproject.toml`, `uv.lock`) con FastAPI, Pydantic, `pydantic-settings`, `uvicorn` y, como dependencias de desarrollo, `pytest`, `httpx` y `ruff`.
- Paquete `api/` con la estructura de capas `routers/`, `services/`, `db_services/`, `repositories/` y `core/`, y una *app factory* (`create_app`) que recibe sus dependencias por inyección. Flujo: `router → service → db_service → repository`. Solo `db_services/` llama a los repositorios y maneja la transacción.
- Prueba de arquitectura en pytest que falla si un módulo fuera de `db_services/` importa `api.repositories`, o si un router importa `db_services` o `repositories`.
- Configuración tipada leída de variables de entorno (`.env.example` documentado). Si la configuración es inválida, la app falla al arrancar con un mensaje claro.
- Middleware que asigna un `trace_id` nuevo a **cada** petición (también a las respuestas 404, 422 y 500) y lo devuelve en el header `X-Trace-Id`. El valor que mande el cliente se ignora.
- Formato de error único `{ error: { code, message, details? }, trace_id }` para 404, 405, 422 y 500. Un error no controlado responde 500 genérico, sin traza de pila ni detalles internos.
- Endpoint `GET /health` que responde `200 { "status": "ok" }`, sin autenticación, para verificar con curl que el servicio está vivo.
- `Dockerfile` de la API y `docker-compose.yml` con el servicio `api`, para levantarla con `docker compose up`.
- Suite de pytest con las pruebas de los puntos anteriores.

## Capabilities

### New Capabilities

- `api-platform`: comportamiento HTTP transversal de la API que todos los endpoints heredan: chequeo de salud, `trace_id` por petición y formato uniforme de errores sin fugas de información interna.

### Modified Capabilities

_Ninguna. No hay specs existentes._

## Requisitos de `docs/mvp.md` que cubre

- **RNF-03 (0 fugas de información interna):** los errores no controlados responden un 500 genérico, sin traza de pila, rutas de archivos ni mensajes de excepción.
- **RNF-08 (trazabilidad):** toda petición recibe un `trace_id` que se devuelve al cliente y que los siguientes cambios propagan a la cola, al worker y a Langfuse.
- **RNF-12 (ejecución local):** la API se levanta con `docker compose up`.
- Ataques de `docs/mvp.md` §8: ninguno de forma directa. Este cambio solo prepara la base donde irán el `auth_guard` (ataque 3) y el `rate_limiter` (ataque 10).

## Fuera de alcance

- Validación de JWT de Supabase (`auth_guard`) y extracción de `customer_id`. Va en su propio cambio.
- Rate limit con Redis y el servicio Redis en `docker-compose.yml`.
- Supabase local, migraciones y esquemas `agent` / `core`.
- Endpoints de negocio: `/v1/attachments`, `/v1/messages`, backfill y escalamiento.
- Worker de arq, LangGraph, LLMPort y Langfuse.
- Chequeo de *readiness* de dependencias (Redis, DB); `/health` solo indica que el proceso está vivo.
- Logs estructurados con enmascaramiento de PII (RNF-09).
- CI y despliegue en la nube.

## Impact

- **Código nuevo:** `api/`, `tests/api/`, `pyproject.toml`, `uv.lock`, `.env.example`, `Dockerfile`, `docker-compose.yml`.
- **APIs:** se publica `GET /health`, el header `X-Trace-Id` y el formato de error, que pasan a ser el contrato de los endpoints futuros.
- **Dependencias:** `fastapi`, `uvicorn[standard]`, `pydantic`, `pydantic-settings`; dev: `pytest`, `httpx`, `ruff`.
- **Docs:** `README.md` gana una sección corta de "cómo correr la API y los tests". `docs/architecture.md` sí cambia: nueva fila de decisión "Capas" y diagramas ajustados para que solo los `db_service` llamen a los repositorios.
