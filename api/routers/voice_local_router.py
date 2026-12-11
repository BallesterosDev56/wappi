from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse
from pydantic import BaseModel

from api.voice.local_call import LocalCallUnavailableError

# --- CONSTANTS ----------------------------------------------------------------

LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1"})
PAGE_PATH = Path(__file__).resolve().parent.parent / "voice" / "local_page.html"
OFFER_TYPE = "offer"
ANSWER_TYPE = "answer"
SDP_PREFIX = "v=0"


# --- MODELS -------------------------------------------------------------------


# The browser's offer.
class LocalOffer(BaseModel):
    sdp: str
    type: str


# Our answer to the browser.
class LocalAnswer(BaseModel):
    sdp: str
    type: str = ANSWER_TYPE


# --- HELPERS ------------------------------------------------------------------


# Lets only loopback clients through; everyone else gets 403.
def require_loopback(request: Request) -> None:
    host = request.client.host if request.client else None
    if host not in LOOPBACK_HOSTS:
        raise HTTPException(status_code=403, detail="loopback only")


# --- ENDPOINTS ----------------------------------------------------------------

voice_local_router = APIRouter(prefix="/voice/local", tags=["voice-local"])


# Serves the minimal call page.
@voice_local_router.get("", response_class=HTMLResponse)
def read_local_page(request: Request) -> HTMLResponse:
    require_loopback(request)
    return HTMLResponse(PAGE_PATH.read_text(encoding="utf-8"))


# Answers the browser's SDP offer and starts the local voice session.
@voice_local_router.post("/offer")
async def post_local_offer(request: Request, offer: LocalOffer) -> LocalAnswer:
    require_loopback(request)
    # 1. Validate the offer before anything is created.
    if offer.type != OFFER_TYPE or not offer.sdp.startswith(SDP_PREFIX):
        raise HTTPException(status_code=422, detail="invalid offer")
    # 2. Read launcher and service on each request so tests can swap them.
    launcher = request.app.state.voice_launcher
    service = request.app.state.local_call_service
    try:
        answer_sdp = await service.start(offer.sdp, launcher)
    except LocalCallUnavailableError as error:
        raise HTTPException(status_code=503, detail="no disponible") from error
    return LocalAnswer(sdp=answer_sdp)
