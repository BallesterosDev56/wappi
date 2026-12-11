import logging

from api.db_services.inbound_message_db_service import ClaimedMessage

logger = logging.getLogger(__name__)


# Stand-in turn until the real pipeline is wired: it only logs the message it received.
async def log_inbound_message(message: ClaimedMessage) -> None:
    logger.info(
        "Inbound message id=%s kind=%s trace=%s", message.id, message.kind, message.trace_id
    )
