# --- CONSTANTS ----------------------------------------------------------------
# Every sentence the voice agent says without the LLM lives here, so none can contain a link.

GREETING_PHRASE = "Hola, soy tu asistente de Rappi. ¿Qué se te antoja pedir hoy?"
GOODBYE_PHRASE = "Se acabó el tiempo de la llamada. Escríbeme al chat y seguimos por ahí. ¡Chao!"
UNLINKED_PHRASE = "Tu número aún no está vinculado a Rappi; te mandé el enlace al chat"

CONFIRM_COMMAND = "confirmo el pedido"
RECEIPT_PHRASE = "Listo, tu pedido va en camino; te mandé el recibo al chat"
CANCELLED_PHRASE = "Listo, anulé el pedido. Dime si quieres pedir otra cosa"
LINK_IN_CHAT_PHRASE = "Te mandé el enlace al chat"
REPEAT_QUESTION_PHRASE = f"No te entendí. Para confirmar el pedido di: {CONFIRM_COMMAND}"
ALREADY_HANDLED_PHRASE = "Tu pedido ya se está procesando; te aviso por el chat"
ORDER_FAILED_PHRASE = "No pude hacer el pedido. Revisa el chat para ver qué pasó"

SUMMARY_TEMPLATE = (
    "Pedido en {store}: {products}. Total {total_words} con envío, a {address}, {payment}. "
    f"Para confirmar di: {CONFIRM_COMMAND}."
)

# Text that lands in the chat next to the receipt and the links.
CHAT_RECEIPT_TEXT = "Pedido confirmado por voz ✅"
CHAT_RECEIPT_WITH_NUMBER_TEXT = "Pedido confirmado por voz ✅ Número: {order_id}"
CHAT_LINK_LABEL = "Abrir en Rappi"
