# Tests de aceptación

Aquí está la definición de "hecho". Los escribe el planificador, el humano los aprueba y quedan congelados.

- Cada criterio de `acceptance` en `docs/TASKS.json` tiene al menos un test aquí.
- Se escriben antes que el código y empiezan en rojo.
- Una rama de tarea que toque esta carpeta falla `make verify`. Para cambiar un test, edítalo en `main` y haz commit.
- Ningún test llama al servidor real de Rappi con herramientas que cambian estado. Usa fixtures o un MCP falso.
