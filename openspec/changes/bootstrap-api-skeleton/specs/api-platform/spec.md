# Spec Delta: api-platform

## Purpose

Define el comportamiento HTTP transversal que todos los endpoints de la API de Mini-Andy heredan: chequeo de salud, identificador de traza por petición y un formato de error uniforme que no filtra información interna.

## ADDED Requirements

### Requirement: Chequeo de salud del proceso

La API SHALL exponer `GET /health`, sin autenticación, que responde `200` con el cuerpo `{ "status": "ok" }` mientras el proceso esté en ejecución. El endpoint MUST NOT consultar dependencias externas (base de datos, Redis) ni revelar versión, entorno o configuración.

#### Scenario: El servicio está vivo

- **WHEN** un cliente envía `GET /health` sin header `Authorization`
- **THEN** la API responde `200` con el cuerpo exacto `{ "status": "ok" }`
- **AND** la respuesta incluye el header `X-Trace-Id`

#### Scenario: Método no permitido en el chequeo de salud

- **WHEN** un cliente envía `POST /health`
- **THEN** la API responde `405` con el cuerpo `{ "error": { "code": "METHOD_NOT_ALLOWED", "message": "Method not allowed" }, "trace_id": "<uuid>" }`

### Requirement: Trace id por petición

La API SHALL asignar un `trace_id` nuevo (UUID v4) a cada petición, incluidas las que terminan en error, y devolverlo en el header de respuesta `X-Trace-Id`. Dos peticiones distintas MUST recibir `trace_id` distintos.

#### Scenario: Petición exitosa recibe trace id

- **WHEN** un cliente envía `GET /health`
- **THEN** la respuesta incluye el header `X-Trace-Id` con un UUID v4 válido

#### Scenario: Peticiones distintas reciben trace id distintos

- **WHEN** un cliente envía dos peticiones `GET /health` seguidas
- **THEN** el header `X-Trace-Id` de la primera respuesta es distinto al de la segunda

#### Scenario: Ruta inexistente también recibe trace id

- **WHEN** un cliente envía `GET /no-existe`
- **THEN** la API responde `404`
- **AND** el header `X-Trace-Id` es igual al campo `trace_id` del cuerpo

### Requirement: El trace id no lo decide el cliente

La API MUST ignorar cualquier header `X-Trace-Id` que envíe el cliente y SHALL generar siempre su propio valor, para que un cliente no pueda colisionar ni suplantar trazas de otras peticiones.

#### Scenario: El cliente intenta imponer su trace id

- **WHEN** un cliente envía `GET /health` con el header `X-Trace-Id: 00000000-0000-4000-8000-000000000000`
- **THEN** la API responde `200`
- **AND** el header `X-Trace-Id` de la respuesta es un UUID v4 distinto de `00000000-0000-4000-8000-000000000000`

### Requirement: Formato uniforme de errores

Toda respuesta de error de la API (4xx y 5xx) SHALL tener el cuerpo `{ "error": { "code": string, "message": string, "details"?: array }, "trace_id": string }`, donde `code` es un identificador estable en mayúsculas y `trace_id` coincide con el header `X-Trace-Id`.

#### Scenario: Ruta inexistente

- **WHEN** un cliente envía `GET /no-existe`
- **THEN** la API responde `404` con el cuerpo `{ "error": { "code": "NOT_FOUND", "message": "Resource not found" }, "trace_id": "<uuid>" }`

#### Scenario: Payload inválido

- **WHEN** un cliente envía a un endpoint con cuerpo validado un JSON al que le falta un campo obligatorio
- **THEN** la API responde `422` con `error.code = "VALIDATION_ERROR"`
- **AND** `error.details` es una lista donde cada elemento tiene `field` (ruta del campo, p. ej. `"body.text"`) y `message`
- **AND** `error.details` no incluye el valor enviado por el cliente

### Requirement: Los errores no controlados no filtran información interna

Ante una excepción no controlada, la API SHALL responder `500` con un mensaje genérico. La respuesta MUST NOT incluir traza de pila, nombre o mensaje de la excepción, rutas de archivos, consultas SQL ni valores de configuración (RNF-03).

#### Scenario: Falla inesperada en un endpoint

- **WHEN** un endpoint lanza una excepción no controlada con el mensaje `"db password=secret at /app/api/repo.py"`
- **THEN** la API responde `500` con el cuerpo exacto `{ "error": { "code": "INTERNAL_ERROR", "message": "Internal server error" }, "trace_id": "<uuid>" }`
- **AND** el cuerpo no contiene `"secret"`, `"/app/"`, `"Traceback"` ni el nombre de la clase de la excepción
- **AND** el header `X-Trace-Id` es igual a `trace_id`, para cruzarlo con el log del servidor

### Requirement: Configuración validada al arrancar

La API SHALL leer su configuración de variables de entorno y MUST negarse a arrancar si un valor obligatorio falta o es inválido, con un mensaje que nombra la variable pero no su valor.

#### Scenario: Variable de entorno inválida

- **WHEN** se arranca la API con `APP_ENV=banana` (valores permitidos: `local`, `test`)
- **THEN** el proceso termina con error antes de aceptar peticiones
- **AND** el mensaje de error menciona `APP_ENV`
