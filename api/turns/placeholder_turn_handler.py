import logging

from api.db_services.inbound_message_db_service import ClaimedMessage

logger = logging.getLogger(__name__)


# Legacy, disconnected helper retained for historical compatibility; current wiring uses
# WorkerPool -> TurnRunner -> PreGate and never calls this function.
async def log_inbound_message(message: ClaimedMessage) -> None:
    logger.info(
        "Inbound message id=%s kind=%s trace=%s", message.id, message.kind, message.trace_id
    )
