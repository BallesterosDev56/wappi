# Arquitectura

## Decisiones base

Estas decisiones aplican a todos los diagramas. Si alguna cambia, se actualiza aquí primero.

| Tema | Decisión |
|---|---|
| Capas | `router → service → db_service → repository`. Solo el `db_service` llama a los repositorios y abre la transacción. Los services tienen la lógica de negocio y nunca tocan repositorios. Un test (`tests/api/test_layer_boundaries.py`) lo hace cumplir |
| Ejecución | Todo local con `docker compose up`: API (FastAPI), worker, Supabase local y Redis. Sin Cloudflare ni Vercel en el MVP |
| Cola de jobs | `arq` (Python sobre Redis). Un solo tipo de job: `process_conversation` |
| Contrato del job | `{ conversationId, customerId, upToSeq, traceId }` con `job_id = conv-{conversationId}-{seq}` (arq ignora duplicados con el mismo id) |
| Estados de mensaje | `RECEIVED` (espera al worker), `FORWARDED` (va a un humano), `PROCESSED` (el worker ya respondió) |
| Estados de conversación | `active`, `escalated`, `resolved`, `abandoned` |
| Escalamientos | Se guardan en `agent.events` con `type = ESCALATED` y un payload `{ reason, summary }`. No hay tabla aparte |
| Realtime al cliente | Solo Broadcast en el canal privado `conversation:{id}`, con `role`, `text`, `created_at` y `seq` |
| Realtime a la bandeja humana | `postgres_changes` sobre `agent.events` (RLS: solo rol agente) |
| Rate limit | En la app: 60 peticiones por cliente por minuto. `INCR rl:{customer_id}` y, si es la primera, `EXPIRE 60`. Al pasar de 60 responde 429 con `Retry-After` = TTL restante. Cubre el ataque 10 |
| Prompts | Versionados en el repo, no en un servicio externo. Langfuse solo para trazas |

## 1. Subir adjunto

```mermaid
sequenceDiagram
    actor Cliente as Cliente (React SPA)
    participant Ctrl as attachment_router.py
    participant Auth as auth_guard.py
    participant RL as rate_limiter.py (Redis)
    participant AttSvc as attachment_service.py
    participant AttDb as attachment_db_service.py
    participant Att as AttachmentRepository
    participant DB as Supabase DB
    participant ST as Supabase Storage (bucket privado)

    Note over ST: El bucket define file_size_limit y allowed_mime_types, así la URL firmada no acepta otra cosa

    Cliente->>Ctrl: POST /v1/attachments (JWT + content_type + size_bytes)
    Ctrl->>Auth: verifyJwt(token)
    break JWT inválido o expirado
        Ctrl-->>Cliente: 401
    end
    Auth-->>Ctrl: customer_id = sub

    Ctrl->>RL: allow(customer_id)
    Note over RL: INCR rl:customer_id, EXPIRE 60 si es la primera petición
    break Más de 60 peticiones en el minuto
        Ctrl-->>Cliente: 429 + Retry-After (TTL restante)
    end

    Ctrl->>Ctrl: Valida content_type permitido y size_bytes máximo
    break Tipo o tamaño no permitido
        Ctrl-->>Cliente: 422
    end

    Ctrl->>AttSvc: createUpload(customerId, contentType, sizeBytes)
    AttSvc->>AttDb: createPendingAttachment(customerId, path)
    AttDb->>Att: createPending(customerId, path)
    Att->>DB: INSERT agent.attachments(id, customer_id, path, status = PENDING_UPLOAD)
    Note over AttSvc,DB: path = customer_id/uuid, lo decide el backend, nunca el cliente
    AttSvc->>ST: createSignedUploadUrl(path)
    ST-->>AttSvc: uploadUrl
    Ctrl-->>Cliente: 201 { attachmentId, uploadUrl }

    Cliente->>ST: PUT uploadUrl (archivo)
```

## 2. Enviar mensaje

```mermaid
sequenceDiagram
    actor Cliente as Cliente (React SPA)
    participant Ctrl as chat_router.py
    participant Auth as auth_guard.py
    participant RL as rate_limiter.py (Redis)
    participant Svc as chat_service.py
    participant ChatDb as chat_db_service.py
    participant Msg as MessageRepository
    participant Conv as ConversationRepository
    participant Att as AttachmentRepository
    participant Evt as EventRepository
    participant DB as Supabase DB
    participant ST as Supabase Storage
    participant Q as Cola arq (Redis)

    Cliente->>Ctrl: POST /v1/messages (JWT + client_message_id + text? + attachment_id?)
    Ctrl->>Ctrl: Middleware asigna trace_id (también a 401, 422 y 429)

    Ctrl->>Auth: verifyJwt(token)
    break Firma, exp, aud o iss inválidos, o role = anon
        Ctrl-->>Cliente: 401
    end
    Auth-->>Ctrl: customer_id = sub
    Note over Ctrl,Auth: La identidad sale del JWT, nunca del texto del mensaje

    Ctrl->>RL: allow(customer_id)
    Note over RL: INCR rl:customer_id, EXPIRE 60 si es la primera petición
    break Más de 60 peticiones en el minuto (ataque 10)
        Ctrl-->>Cliente: 429 + Retry-After (TTL restante)
    end

    Ctrl->>Ctrl: Valida payload (Pydantic): client_message_id UUID, texto o adjunto presente, longitud máxima
    break Payload inválido
        Ctrl-->>Cliente: 422
    end

    Ctrl->>Svc: receiveMessage({ customerId, clientMessageId, text, attachmentId, traceId })

    Svc->>ChatDb: findMessageByClientId(customerId, clientMessageId)
    ChatDb->>Msg: findByClientId(customerId, clientMessageId)
    break Ya existe (el cliente reintentó)
        Svc-->>Ctrl: respuesta original
        Ctrl-->>Cliente: 202 con el mismo cuerpo de la primera vez
    end

    Svc->>Svc: Normaliza texto (NFKC), marca has_hidden_chars, guarda original y normalizado

    opt Trae attachment_id
        Svc->>ChatDb: findUsableAttachment(attachmentId, customerId)
        ChatDb->>Att: findUsable(attachmentId, customerId)
        Att->>DB: SELECT agent.attachments WHERE id AND customer_id AND status = PENDING_UPLOAD
        Svc->>ST: Verifica que el objeto exista en el path registrado
        break No es del cliente, ya se usó o no se subió
            Ctrl-->>Cliente: 422
        end
    end

    Svc->>ChatDb: saveIncomingMessage(customerId, clientMessageId, texto, attachmentId)
    rect rgba(120, 120, 120, 0.12)
        Note over ChatDb,DB: Una sola transacción, la abre chat_db_service
        ChatDb->>Conv: getOrCreateOpen(customerId)
        Conv->>DB: SELECT agent.conversations WHERE customer_id AND status IN (active, escalated) FOR UPDATE
        opt Está active y sin actividad hace más de 30 min
            Conv->>DB: UPDATE status = abandoned
        end
        opt No hay conversación abierta
            Conv->>DB: INSERT agent.conversations(customer_id, status = active)
            Note over Conv,DB: Un índice único parcial garantiza una sola abierta por cliente
        end
        Conv->>DB: UPDATE last_seq = last_seq + 1, last_activity_at = now() RETURNING last_seq
        Conv-->>ChatDb: conversation(id, status, seq)

        opt Trae adjunto
            ChatDb->>Att: claim(attachmentId, customerId)
            Att->>DB: UPDATE agent.attachments SET status = ATTACHED WHERE id AND customer_id AND status = PENDING_UPLOAD
            Note over Att,DB: 0 filas = otro request lo tomó primero, rollback y 422
        end

        ChatDb->>Msg: insert(conversationId, seq, clientMessageId, texto, attachmentId, status)
        Note over ChatDb,Msg: status = FORWARDED si la conversación está escalated, RECEIVED si no
        Msg->>DB: INSERT agent.messages ON CONFLICT (customer_id, client_message_id) DO NOTHING
        Note over Msg,DB: Sin fila = reintento concurrente, rollback y se responde como duplicado

        opt conversation.status = escalated
            ChatDb->>Evt: record(FORWARDED_TO_HUMAN, messageId)
        end
    end
    ChatDb-->>Svc: { conversation, messageId, seq }

    alt conversation.status = escalated
        Note over DB: La bandeja humana lo recibe por postgres_changes en agent.events
        Ctrl-->>Cliente: 202 { status: FORWARDED_TO_HUMAN, conversationId, messageId, seq, trace_id }
    else active
        Svc->>Q: enqueue(process_conversation, { conversationId, customerId, upToSeq: seq, traceId }, job_id = conv-conversationId-seq)
        Note over Svc,Q: Si enqueue falla no se devuelve error, el sweeper lo re-encola
        Ctrl-->>Cliente: 202 { status: ACCEPTED, conversationId, messageId, seq, trace_id }
    end
```

## 3. Leer mensajes (backfill)

```mermaid
sequenceDiagram
    actor Cliente as Cliente (React SPA)
    participant RT as Supabase Realtime
    participant Ctrl as chat_router.py
    participant Auth as auth_guard.py
    participant Svc as chat_service.py
    participant ChatDb as chat_db_service.py
    participant Msg as MessageRepository
    participant DB as Supabase DB

    opt Aún no está suscrito a esta conversación
        Cliente->>RT: Se suscribe al canal privado conversation:conversationId
        Note over Cliente,RT: La RLS de realtime.messages solo deja entrar al dueño de la conversación
    end

    Cliente->>Ctrl: GET /v1/conversations/conversationId/messages?after_seq=seq (JWT)
    Ctrl->>Auth: verifyJwt(token)
    break JWT inválido
        Ctrl-->>Cliente: 401
    end
    Auth-->>Ctrl: customer_id = sub

    Ctrl->>Svc: listMessages(conversationId, customerId, afterSeq)
    Svc->>ChatDb: listMessagesAfter(conversationId, customerId, afterSeq)
    ChatDb->>Msg: listAfter(conversationId, customerId, afterSeq)
    Msg->>DB: SELECT agent.messages JOIN conversations WHERE conversation_id AND customer_id AND seq > after_seq
    break La conversación no existe o no es del cliente
        Ctrl-->>Cliente: 404
    end
    Ctrl-->>Cliente: 200 [ role, text, created_at, seq ]
    Note over Cliente,Ctrl: Se repite al reconectar, para recuperar lo que se perdió por Broadcast
```

## 4. Pedir un humano

```mermaid
sequenceDiagram
    actor Cliente as Cliente (botón Hablar con una persona)
    participant Ctrl as chat_router.py
    participant Auth as auth_guard.py
    participant EscSvc as escalation_service.py
    participant EscDb as escalation_db_service.py
    participant Conv as ConversationRepository
    participant Evt as EventRepository
    participant DB as Supabase DB

    Note over Cliente,Ctrl: Pasa por el rate limit, pero no toca la cola ni el LLM

    Cliente->>Ctrl: POST /v1/conversations/conversationId/escalate (JWT)
    Ctrl->>Auth: verifyJwt(token)
    break JWT inválido o expirado
        Ctrl-->>Cliente: 401
    end
    Auth-->>Ctrl: customer_id = sub

    Ctrl->>EscSvc: escalateByCustomer(conversationId, customerId)

    EscSvc->>EscDb: escalateConversation(conversationId, customerId, summary)
    rect rgba(120, 120, 120, 0.12)
        Note over EscDb,DB: Una sola transacción, la abre escalation_db_service
        EscDb->>Conv: lockOpenOwned(conversationId, customerId)
        Conv->>DB: SELECT agent.conversations WHERE id AND customer_id AND status IN (active, escalated) FOR UPDATE
        break No existe, no es del cliente o ya cerró
            Ctrl-->>Cliente: 404
        end
        break Ya está escalated
            Ctrl-->>Cliente: 200 { status: ESCALATED }
        end
        EscDb->>Conv: markEscalated(conversationId)
        Conv->>DB: UPDATE agent.conversations SET status = escalated
        EscDb->>Evt: record(ESCALATED, { reason: CUSTOMER_REQUEST, summary })
        Evt->>DB: INSERT agent.events
    end

    Note over DB: La bandeja humana lo recibe por postgres_changes en agent.events
    Ctrl-->>Cliente: 200 { status: ESCALATED }
    Note over EscSvc,DB: Si el worker estaba procesando, ve el status escalated al guardar y descarta su respuesta
```

## 5. Sweeper (cron del worker, cada minuto)

```mermaid
sequenceDiagram
    participant Cron as sweeper (cron de arq)
    participant DB as Supabase DB
    participant Q as Cola arq (Redis)

    Cron->>DB: UPDATE agent.conversations SET status = abandoned WHERE status = active AND last_activity_at < now() - 30 min
    Note over Cron,DB: Así la métrica de abandono es real aunque el cliente no vuelva a escribir

    Cron->>DB: SELECT conversation_id, max(seq) FROM agent.messages WHERE status = RECEIVED AND created_at < now() - 30 s GROUP BY conversation_id
    loop Cada conversación atascada
        Cron->>Q: enqueue(process_conversation, { conversationId, customerId, upToSeq, traceId }, job_id = conv-conversationId-upToSeq)
    end
    Note over Cron,Q: El job_id repetido evita duplicar trabajo si el job original sigue en la cola
```

# WORKER

```mermaid
sequenceDiagram
    actor Cliente as Cliente (React SPA)
    participant Queue as Cola arq (Redis)
    participant Worker as agent_worker.py
    participant Graph as SupervisorGraph (LangGraph)
    participant InGuard as input_guard node
    participant Router as router node
    participant Registry as AgentRegistry
    participant Claims as ClaimsAgent (subgrafo)
    participant Tools as QuickBiteGateway (tools)
    participant Policy as PolicyRegistry
    participant Exec as ExecutorRegistry
    participant Resp as responder node
    participant OutGuard as output_guard node
    participant LLM as OpenAI (LLMPort)
    participant DB as Supabase DB
    participant RT as Supabase Realtime
    participant LF as Langfuse (TracingPort)

    Queue->>Worker: process_conversation({ conversationId, customerId, upToSeq, traceId })

    Worker->>Worker: Adquiere lock conv:{conversationId} (Redis SET NX PX)
    alt Lock ocupado (otro job de la misma conversación en curso)
        Worker-->>Queue: Retry con delay corto (mantiene el orden por conversación)
    else Lock adquirido

        Worker->>DB: SELECT agent.messages WHERE conversation_id AND status = RECEIVED AND seq <= upToSeq
        alt No hay mensajes pendientes
            Worker-->>Queue: complete (otro job ya los procesó)
        else Hay mensajes pendientes

            Worker-)LF: startTrace(traceId, conversationId)
            Worker->>DB: SELECT últimos N mensajes de la conversación
            Worker->>Graph: invoke({ customer_id, conversation_id, history, pending_messages, attachment })

            Graph->>InGuard: inspect(pending_messages)
            InGuard->>InGuard: Limita longitud, detecta inyección y enmascara PII
            alt Inyección o abuso evidente
                InGuard-->>Graph: route = REFUSAL
            else Mensaje limpio
                Graph->>Router: classify(message, history)
                Router->>LLM: Structured output { intent, confidence, entities }
                LLM-->>Router: { intent: claim_missing_item, confidence: 0.92, entities: { order_id } }

                alt confidence menor al umbral o intent ambiguo
                    Router-->>Graph: route = CLARIFY
                else Intent claro
                    Graph->>Registry: resolve(intent)
                    alt Intent sin agente registrado
                        Registry-->>Graph: route = ESCALATE (reason: NO_AGENT_FOR_INTENT)
                    else Agente encontrado
                        Graph->>Claims: run(state)

                        Claims->>Tools: getOrder(order_id, customer_id)
                        Tools->>DB: SELECT core.orders WHERE id = order_id AND customer_id = customer_id
                        Tools-->>Claims: order | null

                        alt Pedido inexistente o de otro cliente
                            Claims-->>Graph: route = CLARIFY (respuesta genérica, no confirma si existe)
                        else Pedido válido

                            opt Hay foto adjunta
                                Claims->>Tools: registerEvidence(attachment_path)
                                Tools->>Tools: Calcula perceptual hash
                                Tools->>DB: INSERT agent.evidence(phash) ON CONFLICT (phash) DO NOTHING
                                alt Hash ya usado en otro reclamo
                                    Tools-->>Claims: flags.reused_photo = true
                                else Foto nueva
                                    Tools-->>Claims: evidence_id
                                end
                            end

                            Claims->>Policy: evaluate(action_type = refund, ClaimContext)
                            Policy->>DB: SELECT reembolsos del cliente en los últimos 30 días
                            Policy-->>Claims: Decision { outcome, amount, reason_code, policy_version }
                            Note over Claims,Policy: El LLM nunca decide montos, la política es determinista

                            Claims->>DB: INSERT agent.decisions(decision_id, outcome, amount, policy_version)

                            alt outcome = APPROVE
                                Claims->>Exec: execute(decision)
                                Exec->>DB: INSERT agent.refunds(decision_id UNIQUE) ON CONFLICT DO NOTHING
                                Exec-->>Claims: EXECUTED | ALREADY_EXECUTED
                                Claims-->>Graph: route = RESPOND (decision)
                            else outcome = DENY
                                Claims-->>Graph: route = RESPOND (decision)
                            else outcome = ESCALATE (monto alto, foto reusada o patrón de abuso)
                                Claims-->>Graph: route = ESCALATE (decision.reason_code)
                            end
                        end
                    end
                end
            end

            Graph->>Resp: compose(route, decision)
            alt route = REFUSAL
                Resp->>Resp: Usa la plantilla segura de rechazo (sin LLM)
            else route = RESPOND, CLARIFY o ESCALATE
                Resp->>LLM: Redacta con el prompt versionado del repo y la decisión como hechos cerrados
                LLM-->>Resp: draft
            end

            Resp->>OutGuard: check(draft, decision)
            OutGuard->>OutGuard: Monto igual a decision.amount, sin PII ajena, sin system prompt, sin promesas fuera de política
            alt Falla alguna verificación
                OutGuard-->>Graph: Plantilla segura según route + flag OUTPUT_BLOCKED
            else Pasa
                OutGuard-->>Graph: draft aprobado
            end

            Graph-->>Worker: final_state { response, route, decision_id?, flags }

            rect rgba(120, 120, 120, 0.12)
                Note over Worker,DB: Una sola transacción
                Worker->>DB: SELECT agent.conversations WHERE id FOR UPDATE
                alt El cliente pidió humano mientras se procesaba (status = escalated)
                    Worker->>DB: UPDATE agent.messages SET status = FORWARDED WHERE pendientes
                    Note over Worker,DB: Se descarta la respuesta, el humano ya tiene el caso
                else Sigue active
                    opt route = ESCALATE
                        Worker->>DB: UPDATE agent.conversations SET status = escalated
                        Worker->>DB: INSERT agent.events(ESCALATED, { reason, summary })
                    end
                    Worker->>DB: UPDATE last_seq = last_seq + 1 RETURNING last_seq
                    Worker->>DB: INSERT agent.messages(role = assistant, text = response, seq)
                    Worker->>DB: UPDATE agent.messages SET status = PROCESSED WHERE pendientes
                    Worker->>DB: INSERT agent.events(TURN, trace_id, route, decision_id, flags) con PII enmascarada
                end
            end

            Worker-)RT: Broadcast a conversation:conversationId { role, text, created_at, seq }
            RT-)Cliente: Nuevo mensaje del asistente
            Note over RT,Cliente: Si el Broadcast se pierde, el cliente lo recupera con el backfill

            Worker-)LF: endTrace(costo, latencia, route)
            Note over Worker,LF: Fire and forget, una caída de Langfuse no tumba el job
            Worker->>Worker: Libera lock conv:{conversationId}
            Worker-->>Queue: complete
        end
    end

    alt El job lanza excepción (timeout del LLM, error de DB)
        Worker->>Worker: Libera el lock en finally
        Worker-->>Queue: Retry con backoff
        opt Era el último intento (max_tries)
            Worker->>DB: UPDATE agent.conversations SET status = escalated
            Worker->>DB: INSERT agent.events(ESCALATED, { reason: SYSTEM_FAILURE })
            Worker->>DB: INSERT agent.messages(role = assistant, plantilla "te paso con un agente humano")
            Worker-)RT: Broadcast a conversation:conversationId
        end
    end
```
