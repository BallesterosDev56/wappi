from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse, Response

from api.auth.link_service import LinkService, LinkUnavailableError

link_router = APIRouter(tags=["auth"])


@link_router.get("/link/{token}")
async def open_link(request: Request, token: str) -> Response:
    service: LinkService = request.app.state.link_service
    try:
        return RedirectResponse(await service.open_link(token), status_code=302)
    except LinkUnavailableError:
        return Response(status_code=410)
