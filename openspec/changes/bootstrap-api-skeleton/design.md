# Design: bootstrap-api-skeleton

## Context

El repo es *greenfield*: solo hay `README.md`, `docs/` y `openspec/`. Las decisiones de arquitectura (FastAPI, `trace_id` asignado por middleware también a 401/422/429) ya están en [`docs/architecture.md`](../../../docs/architecture.md) y no se repiten aquí. Este cambio agrega la capa `db_service` (`router → service → db_service → repository`), así que también actualiza ese doc (ver decisión 7). La motivación está en `proposal.md` y el contrato observable en `specs/api-platform/spec.md`.

Este diseño solo fija cómo se organiza el código para que los cambios siguientes (`auth_guard`, `rate_limiter`, endpoints de negocio) se enchufen sin tocar lo que ya funciona.

## Goals / Non-Goals

**Goals:**

- Una estructura de carpetas y una *app factory* donde agregar un router o una dependencia nueva no obligue a editar el código existente (Open/Closed).
- `trace_id` y formato de error resueltos en un solo lugar, para que ningún endpoint los reimplemente.
- Pruebas rápidas con `pytest` + `TestClient`, sin Docker ni servicios externos.

**Non-Goals:**

- Ningún puerto o repositorio real todavía: las carpetas `services/`, `db_services/` y `repositories/` quedan creadas pero vacías (solo `__init__.py`).
- Sin logging estructurado ni enmascaramiento de PII; se usa el `logging` estándar y solo se loguea la excepción con su `trace_id`.
- Sin migraciones: este cambio no toca la base de datos.

## Decisions

### 1. Un solo `pyproject.toml` en la raíz, paquete `api/`

El worker (`worker/`) llegará después y compartirá dependencias (Pydantic, settings). Un único proyecto `uv` en la raíz con los paquetes `api` y, más adelante, `worker` es lo más simple.
*Alternativa descartada:* workspace de `uv` con un `pyproject` por paquete. Agrega complejidad sin beneficio mientras solo exista la API.

### 2. Estructura del paquete

```
api/
  main.py                       # crea la app con create_app(Settings()) para uvicorn
  app_factory.py                # create_app(settings, routers) arma middleware, handlers y routers
  core/
    settings.py                 # Settings (pydantic-settings), APP_ENV: Literal["local", "test"]
    trace_id_middleware.py      # genera uuid4, lo guarda en request.state y en X-Trace-Id
    error_response.py           # construye el cuerpo { error, trace_id }
    exception_handlers.py       # registra handlers para HTTPException, RequestValidationError y Exception
  routers/
    health_router.py            # GET /health
  services/__init__.py          # lógica de negocio, nunca toca repositorios
  db_services/__init__.py       # único lugar que llama a repositorios y maneja la transacción
  repositories/__init__.py
tests/api/
  conftest.py                   # fixture app/cliente con rutas de prueba que fallan a propósito
  test_health.py
  test_trace_id.py
  test_error_responses.py
  test_settings.py
  test_layer_boundaries.py      # revisa los imports entre capas con ast
```

`create_app` recibe `settings` y la lista de routers como parámetros (inyección de dependencias). Así los tests pueden montar routers de prueba —por ejemplo uno que lanza una excepción o que valida un cuerpo— para cubrir los escenarios de 422 y 500 sin agregar endpoints de prueba al código de producción.

### 3. Trace id con middleware ASGI puro, no `BaseHTTPMiddleware`

El middleware genera `uuid4()`, lo guarda en `scope["state"]` y agrega `X-Trace-Id` al enviar los headers de la respuesta. Se escribe como middleware ASGI puro porque `BaseHTTPMiddleware` tiene problemas conocidos con excepciones no controladas y con *streaming*.
El header entrante `X-Trace-Id` se ignora siempre (ver spec). Cuando más adelante haga falta correlacionar con un sistema externo, se agregará un header aparte, no se reutilizará este.

### 4. Handlers de error registrados en la factory

- `StarletteHTTPException` → mapea el status a un `code` estable (`404 → NOT_FOUND`, `405 → METHOD_NOT_ALLOWED`, etc.) con una tabla de constantes, no con `if/else`.
- `RequestValidationError` → `422 VALIDATION_ERROR`, con `details = [{ field, message }]` construido desde `loc` y `msg`. No se incluye `input`, para no devolver lo que mandó el cliente (puede traer PII o texto de inyección).
- `Exception` → loguea la excepción con `trace_id` y responde `500 INTERNAL_ERROR` genérico.

El handler de 500 se registra en la app; Starlette lo ejecuta dentro de `ServerErrorMiddleware`, que está por fuera del middleware de trace id. Por eso el `trace_id` se lee de `request.state` y el header `X-Trace-Id` se escribe también desde el handler, para que la respuesta 500 lo tenga.

### 5. Configuración con `pydantic-settings`

`Settings` lee de entorno (y de `.env` en local). Por ahora solo `APP_ENV: Literal["local", "test"]` con valor por defecto `local`. Al ser `Literal`, un valor inválido hace fallar el arranque con un `ValidationError` que nombra el campo. No se agregan variables que nadie usa todavía (Supabase, Redis, OpenAI); cada cambio suma las suyas.

### 6. Docker

`Dockerfile` basado en `python:3.12-slim` que instala `uv`, copia `pyproject.toml` + `uv.lock`, corre `uv sync --frozen --no-dev` y arranca `uvicorn api.main:app --host 0.0.0.0 --port 8000`. `docker-compose.yml` tiene solo el servicio `api` con el puerto `8000` publicado. Redis y Supabase se agregan en los cambios que los usan.

### 7. Capa `db_service`: único punto de acceso a los repositorios

Flujo de capas: `router → service → db_service → repository`. Cada `db_service` (uno por servicio de negocio: `chat_db_service`, `escalation_db_service`, `attachment_db_service`) es la única capa que conoce a los repositorios. Abre la transacción, coordina varios repositorios dentro de ella y le devuelve objetos de dominio al service. Por ejemplo, el bloque "Una sola transacción" de *Enviar mensaje* vive en `chat_db_service`.

*Por qué:* los services quedan con pura lógica de negocio y se prueban con un `db_service` falso, y la transacción se maneja en un solo lugar.
*Alternativas descartadas:* que el service llame directo a los repositorios (la transacción queda dispersa), o un *Unit of Work* genérico (demasiado para el MVP).
*Cómo se hace cumplir:* `tests/api/test_layer_boundaries.py` recorre `api/` con `ast` y falla si un módulo fuera de `api/db_services/` importa `api.repositories`, o si un módulo de `api/routers/` importa `api.db_services` o `api.repositories`.

Como `docs/architecture.md` muestra services (y en el diagrama 3, el router) llamando directo a los repositorios, este cambio actualiza ese doc: agrega la fila "Capas" a *Decisiones base* y un participante `*_db_service.py` en los diagramas 1 a 4.

## Risks / Trade-offs

- **[Riesgo] La capa `db_service` termina con métodos que solo reenvían una llamada.** → Cada método representa una operación del flujo (`save_incoming_message`), no un CRUD 1 a 1 sobre una tabla.

- **[Riesgo] El handler genérico de 500 puede esconder errores durante el desarrollo.** → Se loguea la excepción completa con su `trace_id` en el servidor; solo la respuesta al cliente es genérica.
- **[Riesgo] `docs/architecture.md` habla de Supabase local dentro de `docker compose up`, pero este cambio solo levanta la API.** → No es una contradicción: el compose crece con cada cambio. La forma de integrar Supabase (CLI vs. compose) se decide en el cambio que lo introduce.
- **[Trade-off] Ignorar el `X-Trace-Id` entrante impide que un cliente correlacione su propia traza.** → Aceptable en el MVP; la SPA usa el `trace_id` que devuelve la API.
