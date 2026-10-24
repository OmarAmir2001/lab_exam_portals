from fastapi import APIRouter, Request, status
from fastapi.responses import JSONResponse

from distributor.signals import Signal

router = APIRouter(prefix="/api/v1", tags=["Health"])


@router.get("/health")
async def health() -> dict[str, str]:
    """Liveness: the process is up. No dependency checks here."""
    return {"signal": Signal.OK.value}


@router.get("/ready")
async def ready(request: Request) -> JSONResponse:
    """Readiness: the database answers."""
    try:
        await request.app.state.db.ping()
    except Exception:  # any failure means "not ready"; details go to the log, not the client
        return JSONResponse({"signal": Signal.NOT_READY.value}, status.HTTP_503_SERVICE_UNAVAILABLE)
    return JSONResponse({"signal": Signal.OK.value})
