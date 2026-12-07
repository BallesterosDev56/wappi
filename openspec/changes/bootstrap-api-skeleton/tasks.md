# Tasks

## 1. Proyecto y configuración

- [ ] 1.1 Crear `pyproject.toml` (Python 3.12) con `fastapi`, `uvicorn[standard]`, `pydantic`, `pydantic-settings` y dev `pytest`, `httpx`, `ruff`; generar `uv.lock` y la estructura de `api/` (incluida `db_services/`) y `tests/api/` del design. Verificar con `uv sync` y `uv run pytest` (0 tests, sin errores de import).
- [ ] 1.2 Implementar `api/core/settings.py` con `APP_ENV: Literal["local", "test"]` y crear `.env.example`. Verificar con `tests/api/test_settings.py`: `APP_ENV=banana` lanza error que menciona `APP_ENV` y no incluye el valor.
- [ ] 1.3 Implementar `tests/api/test_layer_boundaries.py` (ast sobre `api/`): solo `api/db_services/` importa `api.repositories`, y `api/routers/` no importa `api.db_services` ni `api.repositories`. Verificar que pasa, y que falla si se agrega a propósito un `import api.repositories` en `api/services/` (luego se quita).

## 2. App factory y salud

- [ ] 2.1 Implementar `create_app(settings, routers)` en `api/app_factory.py`, `api/main.py` y `api/routers/health_router.py` con `GET /health`. Verificar con `tests/api/test_health.py`: `200 { "status": "ok" }` sin `Authorization`.

## 3. Trace id

- [ ] 3.1 Implementar `api/core/trace_id_middleware.py` (ASGI puro, uuid4, ignora el header entrante) y registrarlo en la factory. Verificar con `tests/api/test_trace_id.py`: header presente y UUID v4, distinto entre dos peticiones, y distinto del `X-Trace-Id` que manda el cliente.

## 4. Formato de errores

- [ ] 4.1 Implementar `api/core/error_response.py` y los handlers de 404/405 (tabla status → `code`) en `api/core/exception_handlers.py`. Verificar con `tests/api/test_error_responses.py`: `GET /no-existe` → 404 `NOT_FOUND` y `POST /health` → 405 `METHOD_NOT_ALLOWED`, ambos con `trace_id` igual al header.
- [ ] 4.2 Agregar el handler de `RequestValidationError` (422 `VALIDATION_ERROR`, `details` con `field` y `message`, sin `input`). Verificar en `test_error_responses.py` montando un router de prueba con cuerpo validado desde `conftest.py`.
- [ ] 4.3 Agregar el handler genérico de `Exception` (500 `INTERNAL_ERROR`, log con `trace_id`, header `X-Trace-Id` en la respuesta). Verificar en `test_error_responses.py` con un router de prueba que lanza `RuntimeError("db password=secret at /app/api/repo.py")`: el cuerpo no contiene `secret`, `/app/`, `Traceback` ni `RuntimeError`.

## 5. Ejecución local y docs

- [ ] 5.1 Crear `Dockerfile` y `docker-compose.yml` (servicio `api`, puerto 8000). Verificar manualmente: `docker compose up --build` y `curl -i localhost:8000/health` devuelve 200 con `X-Trace-Id`.
- [ ] 5.2 Agregar al `README.md` la sección "Correr la API y los tests" (`uv sync`, `uv run pytest`, `docker compose up`). Verificar ejecutando los comandos tal cual están escritos, y que `uv run ruff check .` pasa sin errores.
- [ ] 5.3 Actualizar `docs/architecture.md`: fila "Capas" en *Decisiones base* (`router → service → db_service → repository`, solo el db_service llama a repositorios y abre la transacción) y participante `*_db_service.py` en los diagramas 1 a 4; el router del diagrama 3 pasa por `chat_service` → `chat_db_service`. Verificar que ningún diagrama muestra un router o service llamando directo a un `*Repository`.
