## 1. Subir adjunto

```mermaid
sequenceDiagram
    actor Cliente as Cliente (React SPA en Vercel)
    participant Ctrl as attachment_router.py
    participant Auth as auth_guard.py
    participant AttSvc as attachment_service.py
    participant Att as AttachmentRepository
    participant DB as Supabase DB
    participant ST as Supabase Storage (bucket privado)

    Note over Cliente,Ctrl: Pasa por Cloudflare y por el rate limit de la app igual que POST /v1/messages

    Cliente->>Ctrl: POST /v1/attachments (JWT + content_type + size_bytes)
    Ctrl->>Auth: verifyJwt(token)
    break JWT inválido o expirado
        Auth-->>Ctrl: Unauthorized
        Ctrl-->>Cliente: 401
    end
    Auth-->>Ctrl: customer_id = sub

    Ctrl->>Ctrl: Valida content_type en lista permitida y size_bytes máximo
    break Tipo o tamaño no permitido
        Ctrl-->>Cliente: 422
    end

    Ctrl->>AttSvc: createUpload(customerId, contentType, sizeBytes)
    AttSvc->>Att: createPending(customerId, path)
    Att->>DB: INSERT agent.attachments(id, customer_id, path, status = PENDING_UPLOAD)
    Note over AttSvc,DB: path = customer_id/uuid, lo decide el backend, nunca el cliente
    AttSvc->>ST: createSignedUploadUrl(path)
    ST-->>AttSvc: uploadUrl
    AttSvc-->>Ctrl: { attachmentId, uploadUrl }
    Ctrl-->>Cliente: 201 { attachmentId, uploadUrl }

    Cliente->>ST: PUT uploadUrl (archivo)
```

## 2. Enviar mensaje

```mermaid
sequenceDiagram
    actor Cliente as Cliente (React SPA en Vercel)
    participant CF as Cloudflare (WAF + rate limit por IP)
    participant Ctrl as chat_router.py
    participant Auth as auth_guard.py
    participant RL as rate_limiter.py (Redis)
    participant Svc as chat_service.py
    participant Msg as MessageRepository
    participant Conv as ConversationRepository
    participant Att as AttachmentRepository
    participant Evt as EventRepository
    participant DB as Supabase DB
    participant ST as Supabase Storage
    participant Q as BullMQ (Redis)
    participant RT as Supabase Realtime

    Cliente->>CF: POST /v1/messages (JWT + client_message_id + text? + attachment_id?)
    break Excede el límite por IP
        CF-->>Cliente: 429
    end
    CF->>Ctrl: Reenvía el request
    Ctrl->>Ctrl: Middleware asigna trace_id (también a 401, 422 y 429)

    Ctrl->>Auth: verifyJwt(token)
    break Firma, exp, aud o iss inválidos, o role = anon
        Auth-->>Ctrl: Unauthorized
        Ctrl-->>Cliente: 401
    end
    Auth-->>Ctrl: customer_id = sub
    Note over Ctrl,Auth: La identidad sale del JWT, nunca del texto del mensaje

    Ctrl->>RL: allow(customer_id)
    break Supera el token bucket del cliente (ataque 10)
        RL-->>Ctrl: denied
        Ctrl-->>Cliente: 429 + Retry-After
    end

    Ctrl->>Ctrl: Valida payload (Pydantic): client_message_id UUID, texto o adjunto presente, longitud máxima
    break Payload inválido
        Ctrl-->>Cliente: 422
    end

    Ctrl->>Svc: receiveMessage({ customerId, clientMessageId, text, attachmentId, traceId })

    Svc->>Msg: findByClientId(customerId, clientMessageId)
    Msg->>DB: SELECT agent.messages WHERE customer_id AND client_message_id
    break Ya existe (el cliente reintentó)
        Msg-->>Svc: mensaje existente
        Svc-->>Ctrl: { status original, conversationId, messageId, seq }
        Ctrl-->>Cliente: 202 con el mismo cuerpo de la primera vez
    end

    Svc->>Svc: Normaliza texto (NFKC), marca has_hidden_chars, conserva original y normalizado

    opt Trae attachment_id
        Svc->>Att: findUsable(attachmentId, customerId)
        Att->>DB: SELECT agent.attachments WHERE id AND customer_id AND status = PENDING_UPLOAD
        Svc->>ST: Verifica que el objeto exista en el path registrado
        break No es del cliente, ya se usó o no se subió
            Svc-->>Ctrl: AttachmentRejected
            Ctrl-->>Cliente: 422
        end
    end

    rect rgba(120, 120, 120, 0.12)
        Note over Svc,DB: Una sola transacción
        Svc->>Conv: getOrCreateOpen(customerId)
        Conv->>DB: SELECT agent.conversations WHERE customer_id AND status NOT IN (resolved, abandoned) FOR UPDATE
        opt Abierta, no escalada y sin actividad hace más de 30 min
            Conv->>DB: UPDATE status = abandoned
        end
        opt No hay conversación abierta
            Conv->>DB: INSERT agent.conversations(customer_id, status = active) ON CONFLICT DO NOTHING
            Conv->>DB: SELECT de nuevo FOR UPDATE
            Note over Conv,DB: El índice único parcial garantiza una sola abierta por cliente
        end
        Conv->>DB: UPDATE last_seq = last_seq + 1, last_activity_at = now() RETURNING last_seq
        Conv-->>Svc: conversation(id, status, seq)

        opt Trae adjunto
            Svc->>Att: claim(attachmentId, customerId)
            Att->>DB: UPDATE agent.attachments SET status = ATTACHED WHERE id AND customer_id AND status = PENDING_UPLOAD
            Note over Att,DB: 0 filas = otro request lo tomó primero, rollback y 422
        end

        Svc->>Msg: insert(conversationId, seq, clientMessageId, texto, attachmentId, status)
        Note over Svc,Msg: status = FORWARDED si la conversación está escalated, RECEIVED si no
        Msg->>DB: INSERT agent.messages ON CONFLICT (customer_id, client_message_id) DO NOTHING RETURNING id
        Note over Msg,DB: Sin fila = reintento concurrente, rollback y se responde como duplicado

        opt conversation.status = escalated
            Svc->>Evt: record(FORWARDED_TO_HUMAN, messageId)
            Evt->>DB: INSERT agent.events
        end
    end

    alt conversation.status = escalated
        DB-)RT: postgres_changes en agent.events llega a la bandeja humana (RLS solo rol agente)
        Svc-->>Ctrl: { status: FORWARDED_TO_HUMAN, conversationId, messageId, seq }
    else active o awaiting_customer
        Svc->>Q: add(process_conversation, { conversationId, customerId, upToSeq, traceId }, jobId = conv-conversationId-seq)
        Note over Svc,Q: Si add falla no se devuelve error, el sweeper re-encola mensajes RECEIVED con más de 30 s
        Svc-->>Ctrl: { status: ACCEPTED, conversationId, messageId, seq }
    end
    Ctrl-->>Cliente: 202 { status, conversationId, messageId, seq, trace_id }

    opt Aún no está suscrito a esta conversación
        Cliente->>RT: Se suscribe al canal privado conversation:conversationId
    end
    Cliente->>Ctrl: GET /v1/conversations/conversationId/messages?after_seq=seq
    Note over Cliente,Ctrl: Backfill de lo que llegó antes de suscribirse, se repite al reconectar
    Ctrl-->>Cliente: 200 [ role, text, created_at, seq ]
    Note over RT,Cliente: El worker publica por Broadcast solo role, text, created_at y seq, nunca columnas internas
```

## 3. Pedir un humano

```mermaid
sequenceDiagram
    actor Cliente as Cliente (botón Hablar con una persona)
    participant Ctrl as chat_router.py
    participant Auth as auth_guard.py
    participant EscSvc as escalation_service.py
    participant Conv as ConversationRepository
    participant Evt as EventRepository
    participant DB as Supabase DB
    participant RT as Supabase Realtime

    Note over Cliente,Ctrl: Pasa por Cloudflare y rate limit, pero no toca la cola ni el LLM

    Cliente->>Ctrl: POST /v1/conversations/conversationId/escalate (JWT)
    Ctrl->>Auth: verifyJwt(token)
    break JWT inválido o expirado
        Auth-->>Ctrl: Unauthorized
        Ctrl-->>Cliente: 401
    end
    Auth-->>Ctrl: customer_id = sub

    Ctrl->>EscSvc: escalateByCustomer(conversationId, customerId)

    rect rgba(120, 120, 120, 0.12)
        Note over EscSvc,DB: Una sola transacción
        EscSvc->>Conv: lockOpenOwned(conversationId, customerId)
        Conv->>DB: SELECT agent.conversations WHERE id AND customer_id AND status NOT IN (resolved, abandoned) FOR UPDATE
        break No existe, no es del cliente o ya cerró
            EscSvc-->>Ctrl: NotFound
            Ctrl-->>Cliente: 404
        end
        break Ya está escalated
            EscSvc-->>Ctrl: ALREADY_ESCALATED
            Ctrl-->>Cliente: 200 { status: ESCALATED }
        end
        EscSvc->>Conv: markEscalated(conversationId, reason = CUSTOMER_REQUEST)
        Conv->>DB: UPDATE agent.conversations SET status = escalated
        EscSvc->>Evt: record(ESCALATED, reason = CUSTOMER_REQUEST, resumen básico)
        Evt->>DB: INSERT agent.events (pedido, últimos mensajes, motivo)
    end

    DB-)RT: postgres_changes llega a la bandeja humana
    Ctrl-->>Cliente: 200 { status: ESCALATED }
    Note over EscSvc,DB: El worker revisa el status antes de responder, si ya es escalated descarta su respuesta
```
