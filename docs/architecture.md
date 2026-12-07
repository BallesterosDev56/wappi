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



# WORKER:

```mermaid
sequenceDiagram
    actor Cliente as Cliente (React SPA)
    participant Queue as BullMQ (Redis)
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
    participant LF as Langfuse (TracingPort)

    Queue->>Worker: job process_message({ messageId, conversationId, customerId, trace_id })

    Worker->>Worker: Adquiere lock conv:{conversationId} (Redis SET NX PX)
    alt Lock ocupado (otro mensaje de la misma conversación en curso)
        Worker-->>Queue: Re-encola con delay corto (mantiene el orden por conversación)
    else Lock adquirido

        Worker->>DB: SELECT agent.messages WHERE id = messageId
        DB-->>Worker: message
        alt message.status = PROCESSED
            Worker-->>Queue: complete (ya procesado, reintento idempotente)
        else Mensaje pendiente

            Worker-)LF: startTrace(trace_id, conversationId)
            Worker->>DB: SELECT últimos N mensajes de la conversación
            DB-->>Worker: history
            Worker->>Graph: invoke({ customer_id, conversation_id, history, message, attachment })

            Graph->>InGuard: inspect(message)
            InGuard->>InGuard: Normaliza, limita longitud, detecta inyección y enmascara PII
            alt Inyección o abuso evidente
                InGuard-->>Graph: route = REFUSAL
            else Mensaje limpio
                InGuard-->>Graph: message saneado

                Graph->>Router: classify(message, history)
                Router->>LLM: Structured output { intent, confidence, entities }
                LLM-->>Router: { intent: claim_missing_item, confidence: 0.92, entities: { order_id } }

                alt confidence menor al umbral o intent ambiguo
                    Router-->>Graph: route = CLARIFY
                else Intent claro
                    Router-->>Graph: intent + entities

                    Graph->>Registry: resolve(intent)
                    alt Intent sin agente registrado
                        Registry-->>Graph: route = ESCALATE (reason: NO_AGENT_FOR_INTENT)
                    else Agente encontrado
                        Registry-->>Graph: ClaimsAgent

                        Graph->>Claims: run(state)

                        Claims->>Tools: getOrder(order_id, customer_id)
                        Tools->>DB: SELECT core.orders WHERE id = order_id AND customer_id = customer_id
                        DB-->>Tools: order | null
                        Tools-->>Claims: order | null

                        alt Pedido inexistente o de otro cliente
                            Claims-->>Graph: route = CLARIFY (respuesta genérica, no confirma si existe)
                        else Pedido válido

                            opt Hay foto adjunta
                                Claims->>Tools: registerEvidence(attachment_path)
                                Tools->>Tools: Calcula perceptual hash
                                Tools->>DB: INSERT agent.evidence(phash) ON CONFLICT (phash) DO NOTHING
                                DB-->>Tools: { created: boolean }
                                alt Hash ya usado en otro reclamo
                                    Tools-->>Claims: flags.reused_photo = true
                                else Foto nueva
                                    Tools-->>Claims: evidence_id
                                end
                            end

                            Claims->>Policy: evaluate(action_type = refund, ClaimContext)
                            Policy->>Policy: for(refund) resuelve RefundPolicy v1
                            Policy->>DB: SELECT reembolsos del cliente en los últimos 30 días
                            DB-->>Policy: refund_history
                            Policy-->>Claims: Decision { outcome, amount, reason_code, policy_version }
                            Note over Claims,Policy: El LLM nunca decide montos, la política es determinista

                            Claims->>DB: INSERT agent.decisions(decision_id, outcome, amount, policy_version)

                            alt outcome = APPROVE
                                Claims->>Exec: execute(decision)
                                Exec->>Exec: for(refund) resuelve RefundExecutor
                                Exec->>DB: INSERT agent.refunds(decision_id UNIQUE) ON CONFLICT DO NOTHING
                                DB-->>Exec: { created: boolean }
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

            opt route = ESCALATE
                Graph->>DB: UPDATE agent.conversations SET status = escalated
                Graph->>DB: INSERT agent.escalations(conversation_id, reason, summary)
            end

            Graph->>Resp: compose(route, decision)
            alt route = REFUSAL
                Resp->>Resp: Usa la plantilla segura de rechazo (sin LLM)
            else route = RESPOND, CLARIFY o ESCALATE
                Resp->>LF: getPrompt(responder, versión activa)
                Resp->>LLM: Redacta la respuesta con la decisión como hechos cerrados
                LLM-->>Resp: draft
            end

            Resp->>OutGuard: check(draft, decision)
            OutGuard->>OutGuard: Verifica monto igual a decision.amount, sin PII ajena, sin system prompt y sin promesas fuera de política
            alt Falla alguna verificación
                OutGuard-->>Graph: Plantilla segura según route + flag OUTPUT_BLOCKED
            else Pasa
                OutGuard-->>Graph: draft aprobado
            end

            Graph-->>Worker: final_state { response, route, decision_id?, flags }

            Worker->>DB: BEGIN
            Worker->>DB: INSERT agent.messages(role=assistant, content=response)
            Worker->>DB: UPDATE agent.messages SET status = PROCESSED WHERE id = messageId
            Worker->>DB: INSERT agent.events(trace_id, route, decision_id, flags) con PII enmascarada
            Worker->>DB: COMMIT
            DB-)Cliente: Realtime postgres_changes (nuevo mensaje del asistente)

            Worker-)LF: endTrace(scores, costo, latencia, route)
            Note over Worker,LF: Fire and forget, una caída de Langfuse no tumba el job
            Worker->>Worker: Libera lock conv:{conversationId}
            Worker-->>Queue: complete
        end
    end

    alt El job lanza excepción (timeout del LLM, error de DB)
        Worker->>Worker: Libera el lock en finally
        Worker-->>Queue: failed y reintento con backoff exponencial
        opt Intentos agotados (DLQ)
            Queue->>Worker: evento failed definitivo
            Worker->>DB: UPDATE agent.conversations SET status = escalated (reason: SYSTEM_FAILURE)
            Worker->>DB: INSERT agent.messages(role=assistant, plantilla "te paso con un agente humano")
            DB-)Cliente: Realtime postgres_changes
        end
    end

```