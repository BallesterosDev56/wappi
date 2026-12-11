from pipecat.transports.smallwebrtc.connection import SmallWebRTCConnection

from api.voice.session_contracts import NegotiatedMedia

# --- CONSTANTS ----------------------------------------------------------------

OFFER_TYPE = "offer"
DEFAULT_CONNECTION_TIMEOUT_S = 20


# Negotiates call media with Pipecat's SmallWebRTC connection (the only place pipecat is imported).
class SmallWebRTCNegotiator:
    # Keeps the ICE servers and how long a connection may take to come up.
    def __init__(
        self, ice_servers: list[str], connection_timeout_secs: int = DEFAULT_CONNECTION_TIMEOUT_S
    ) -> None:
        self._ice_servers = ice_servers
        self._connection_timeout_secs = connection_timeout_secs

    # Creates the peer from the offer and returns its answer with the connection.
    async def negotiate(self, offer_sdp: str) -> NegotiatedMedia:
        connection = SmallWebRTCConnection(self._ice_servers, self._connection_timeout_secs)
        try:
            await connection.initialize(sdp=offer_sdp, type=OFFER_TYPE)
            answer = connection.get_answer()
        except Exception:
            await connection.disconnect()
            raise
        return NegotiatedMedia(answer_sdp=answer["sdp"], connection=connection)

    # Disconnects the peer so ports and tasks are freed.
    async def close(self, media: NegotiatedMedia) -> None:
        await media.connection.disconnect()
