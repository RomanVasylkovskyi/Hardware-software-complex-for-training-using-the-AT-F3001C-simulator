"""
FastAPI Gateway Aggregator Application.
Unites telemetry-service and analytics-service.
Mounts and serves the Instructor Panel avionics web interface.
"""

import logging
import secrets
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import quote

import httpx
from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, Request, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles

from pydantic import BaseModel, Field

try:
    from . import auth
    from .aggregator import StreamAggregator
    from .config import settings
    from .flight_journal import FlightJournal, JournalError
    from .latency_monitor import LatencyMonitor
    from .ws_manager import WebSocketManager
except ImportError:
    import auth
    from aggregator import StreamAggregator
    from config import settings
    from flight_journal import FlightJournal, JournalError
    from latency_monitor import LatencyMonitor
    from ws_manager import WebSocketManager

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("gateway.main")

# Instantiate core components
aggregator = StreamAggregator(settings)
latency_monitor = LatencyMonitor()
latency_monitor.enabled = False  # latency is measured only while the journal records
ws_manager = WebSocketManager(settings, aggregator, latency_monitor)
journal = FlightJournal(
    root=settings.resolve_journal_dir(),
    max_rate_hz=settings.JOURNAL_MAX_RATE_HZ,
    aircraft=settings.AIRCRAFT_LABEL,
    airport_icao=settings.AIRPORT_ICAO,
    runway_ident=settings.RUNWAY_IDENT,
)


def _record_ingest(telemetry: Dict[str, Any], source_time: Optional[float], gateway_rx: float) -> None:
    if source_time is not None:
        latency_monitor.record_ingest(source_time, gateway_rx)


aggregator.telemetry_listeners.extend([_record_ingest, journal.on_telemetry])
aggregator.analytics_listeners.append(journal.on_analytics)
latency_monitor.sample_listeners.append(journal.on_latency_samples)


def is_instructor(request: Request, token: Optional[str] = None) -> bool:
    """Logged in with INSTRUCTOR_PASSWORD, or sent INSTRUCTOR_TOKEN (scripts, vision client)."""
    if not settings.INSTRUCTOR_TOKEN and not settings.INSTRUCTOR_PASSWORD:
        return True  # development machine: nothing configured
    if settings.INSTRUCTOR_TOKEN and token and secrets.compare_digest(token, settings.INSTRUCTOR_TOKEN):
        return True
    return auth.session_valid(request.cookies.get(auth.COOKIE_NAME), settings.INSTRUCTOR_PASSWORD)


def require_instructor(request: Request, x_instructor_token: Optional[str] = Header(default=None)) -> None:
    """
    Guard for endpoints that change what every station sees (replay, live mode, uploads)
    and for instructor-only data. Students and tablets only need the read-only WebSocket stream.
    """
    if not is_instructor(request, x_instructor_token):
        raise HTTPException(status_code=401, detail="Instructor login required")


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Lifecycle manager for startup and shutdown background tasks."""
    logger.info("Initializing Gateway Service on port %d...", settings.PORT)
    if not settings.INSTRUCTOR_PASSWORD:
        logger.warning("INSTRUCTOR_PASSWORD is not set: the instructor page is open to every client on the network.")
    if not settings.INSTRUCTOR_TOKEN and not settings.INSTRUCTOR_PASSWORD:
        logger.warning(
            "Neither INSTRUCTOR_PASSWORD nor INSTRUCTOR_TOKEN is set: control endpoints are open to every client."
        )
    await aggregator.start()
    await ws_manager.start()
    yield
    logger.info("Shutting down Gateway Service...")
    await ws_manager.stop()
    await aggregator.stop()
    try:
        journal.close()
    except OSError:
        logger.exception("Failed to close the flight journal cleanly")


app = FastAPI(
    title="AT-F3001C Simulator Gateway Service",
    description="Central real-time aggregator and WebSocket gateway for the AT-F3001C flight simulator complex",
    version="1.0.0",
    lifespan=lifespan,
)

# Enable CORS for cross-origin tablet clients
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,  # "*" with credentials is rejected by browsers; the panel is same-origin
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def instructor_page_guard(request: Request, call_next):
    """The instructor page (/ and /index.html) needs a login; tablet screens (?view=pfd...) do not."""
    if (
        settings.INSTRUCTOR_PASSWORD
        and request.method == "GET"
        and request.url.path in ("/", "/index.html")
        and request.query_params.get("view") not in auth.TABLET_VIEWS
        and not is_instructor(request)
    ):
        target = request.url.path + (f"?{request.url.query}" if request.url.query else "")
        return RedirectResponse(f"/login.html?next={quote(target, safe='')}", status_code=303)
    return await call_next(request)


@app.get("/health", summary="Service Health Check")
async def health_check() -> Dict[str, Any]:
    """Basic health check indicating gateway operational status and microservice reachability."""
    return {
        "status": "ok",
        "service": "gateway-service",
        "service_status": dict(aggregator.service_status),
    }


@app.get("/api/status", summary="Comprehensive Gateway Status")
async def get_system_status() -> Dict[str, Any]:
    """Full diagnostic inspection of aggregator, upstream microservices, and connected clients."""
    return {
        "service": "gateway-service",
        "aggregator": aggregator.get_status_summary(),
        "websocket": ws_manager.get_stats(),
        "airport": {
            "icao": settings.AIRPORT_ICAO,
            "runway": settings.RUNWAY_IDENT,
        },
    }


@app.get("/api/auth/check", summary="Validate Instructor Token", dependencies=[Depends(require_instructor)])
async def auth_check() -> Dict[str, Any]:
    return {"status": "ok", "auth_required": bool(settings.INSTRUCTOR_TOKEN or settings.INSTRUCTOR_PASSWORD)}


class LoginRequest(BaseModel):
    password: str = Field(..., max_length=256)


@app.get("/api/auth/session", summary="Is This Browser Logged In as the Instructor")
async def auth_session(request: Request) -> Dict[str, Any]:
    return {"password_required": bool(settings.INSTRUCTOR_PASSWORD), "instructor": is_instructor(request)}


@app.post("/api/auth/login", summary="Instructor Login (INSTRUCTOR_PASSWORD)")
async def auth_login(credentials: LoginRequest) -> JSONResponse:
    if not settings.INSTRUCTOR_PASSWORD:
        return JSONResponse({"status": "ok", "password_required": False})
    if not auth.password_matches(credentials.password, settings.INSTRUCTOR_PASSWORD):
        logger.warning("Rejected instructor login attempt")
        raise HTTPException(status_code=401, detail="Невірний пароль")
    lifetime = settings.INSTRUCTOR_SESSION_HOURS * 3600.0
    response = JSONResponse({"status": "ok", "password_required": True})
    response.set_cookie(
        auth.COOKIE_NAME,
        auth.make_session(settings.INSTRUCTOR_PASSWORD, lifetime),
        max_age=int(lifetime),
        httponly=True,
        samesite="strict",
        path="/",
    )
    return response


@app.get("/api/clients", summary="Screens Connected to the Stream", dependencies=[Depends(require_instructor)])
async def connected_clients() -> Dict[str, Any]:
    return {"clients": ws_manager.client_list()}


@app.get("/api/telemetry", summary="Latest Unified Payload Snapshot")
async def get_latest_telemetry() -> Dict[str, Any]:
    """Return the most recent aggregated avionics snapshot."""
    return aggregator.get_unified_payload()


# ================= DATA SOURCE & REPLAY PROXY ENDPOINTS =================

@app.get("/api/replay/status", summary="Get Replay Status")
async def get_replay_status() -> Dict[str, Any]:
    """Proxy query to telemetry-service for active replay status."""
    url = f"{settings.TELEMETRY_HTTP_URL}/replay/status"
    try:
        async with httpx.AsyncClient(timeout=3.0) as client:
            resp = await client.get(url)
            return resp.json()
    except Exception as e:
        return {"mode": "unknown", "is_running": False, "error": str(e)}


@app.get("/api/replay/files", summary="List Available Replay Files")
async def list_replay_files() -> Dict[str, Any]:
    """Proxy query to telemetry-service for stored flight recordings."""
    url = f"{settings.TELEMETRY_HTTP_URL}/replay/files"
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            resp = await client.get(url)
            return resp.json()
    except Exception as e:
        return {"files": [], "error": str(e)}


@app.post("/api/replay/start", summary="Start Flight Data Replay", dependencies=[Depends(require_instructor)])
async def start_replay(payload: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Proxy command to start replay engine on telemetry-service."""
    url = f"{settings.TELEMETRY_HTTP_URL}/replay/start"
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.post(url, json=payload or {})
            if resp.status_code != 200:
                raise HTTPException(status_code=resp.status_code, detail=resp.text)
            return resp.json()
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Failed to contact telemetry service: {e}")


@app.post("/api/replay/stop", summary="Stop Flight Data Replay", dependencies=[Depends(require_instructor)])
async def stop_replay() -> Dict[str, Any]:
    """Proxy command to stop replay engine on telemetry-service."""
    url = f"{settings.TELEMETRY_HTTP_URL}/replay/stop"
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            resp = await client.post(url)
    except httpx.HTTPError as e:
        raise HTTPException(status_code=502, detail=f"Failed to contact telemetry service: {e}")
    if resp.status_code != 200:
        raise HTTPException(status_code=resp.status_code, detail=resp.text)
    return resp.json()


@app.post("/api/mode/live", summary="Switch to Live UDP Mode", dependencies=[Depends(require_instructor)])
@app.post("/api/telemetry/mode/live", summary="Switch to Live UDP Mode (alias)", dependencies=[Depends(require_instructor)])
async def switch_mode_live() -> Dict[str, Any]:
    """Proxy command to switch telemetry-service to online X-Plane UDP ingestion."""
    url = f"{settings.TELEMETRY_HTTP_URL}/telemetry/mode/live"
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            resp = await client.post(url)
    except httpx.HTTPError as e:
        raise HTTPException(status_code=502, detail=f"Failed to switch to live mode: {e}")
    if resp.status_code != 200:
        raise HTTPException(status_code=resp.status_code, detail=resp.text)
    return resp.json()


@app.post("/api/replay/upload", summary="Upload Flight File and Start Replay", dependencies=[Depends(require_instructor)])
async def upload_flight_file(
    file: UploadFile = File(...),
    start_immediately: bool = Form(True),
    speed: float = Form(1.0),
    loop: bool = Form(True),
) -> Dict[str, Any]:
    """Proxy multipart file upload from instructor station to telemetry-service."""
    url = f"{settings.TELEMETRY_HTTP_URL}/replay/upload"
    try:
        # Stream the spooled upload instead of loading a 26 MB Data.txt into memory twice.
        await file.seek(0)
        files = {"file": (file.filename, file.file, file.content_type or "application/octet-stream")}
        data = {
            "start_immediately": "true" if start_immediately else "false",
            "speed": str(speed),
            "loop": "true" if loop else "false",
        }
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.post(url, files=files, data=data)
            if resp.status_code != 200:
                raise HTTPException(status_code=resp.status_code, detail=resp.text)
            return resp.json()
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Upload proxy error: {e}")


# ================= FLIGHT JOURNAL (CSV) & END-TO-END LATENCY =================

class JournalStartRequest(BaseModel):
    student: str = Field("", max_length=120, description="Student name or call sign")
    scenario: str = Field("", max_length=120, description="Exercise, e.g. 'Коло UKLL RWY 13'")
    notes: str = Field("", max_length=1000, description="Free-form instructor notes")


@app.get("/api/journal/status", summary="Flight Journal Recording Status")
async def journal_status() -> Dict[str, Any]:
    return journal.status()


@app.post("/api/journal/start", summary="Start Recording a Flight Journal", dependencies=[Depends(require_instructor)])
async def journal_start(request: Optional[JournalStartRequest] = None) -> Dict[str, Any]:
    req = request or JournalStartRequest()
    try:
        status = journal.start(student=req.student, scenario=req.scenario, notes=req.notes)
    except JournalError as e:
        raise HTTPException(status_code=409, detail=str(e))
    except OSError as e:
        logger.exception("Cannot create flight journal session")
        raise HTTPException(status_code=500, detail=f"Cannot create journal files: {e}")
    # Each recording gets its own latency table.
    latency_monitor.reset()
    latency_monitor.enabled = True
    return status


@app.post("/api/journal/stop", summary="Stop Recording the Flight Journal", dependencies=[Depends(require_instructor)])
async def journal_stop() -> Dict[str, Any]:
    latency_monitor.enabled = False  # the table keeps the stopped session's figures
    try:
        return journal.stop()
    except JournalError as e:
        raise HTTPException(status_code=409, detail=str(e))
    except OSError as e:
        logger.exception("Cannot finalize flight journal session")
        raise HTTPException(status_code=500, detail=f"Cannot finalize journal files: {e}")


@app.get("/api/journal/sessions", summary="List Recorded Flight Journal Sessions")
async def journal_sessions() -> Dict[str, Any]:
    try:
        return {"sessions": journal.list_sessions()}
    except OSError as e:
        raise HTTPException(status_code=500, detail=f"Cannot read journal directory: {e}")


@app.get("/api/journal/sessions/{session_id}/files/{file_name}", summary="Download One Journal File")
async def journal_file(session_id: str, file_name: str) -> FileResponse:
    try:
        path = journal.session_file(session_id, file_name)
    except FileNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e))
    media_type = "application/json" if file_name.endswith(".json") else "text/csv"
    return FileResponse(path, media_type=media_type, filename=f"{session_id}_{file_name}")


@app.get("/api/journal/sessions/{session_id}/archive", summary="Download a Journal Session as ZIP")
async def journal_archive(session_id: str) -> Response:
    try:
        content = journal.session_archive(session_id)
    except FileNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e))
    return Response(
        content=content,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="flight_{session_id}.zip"'},
    )


@app.delete("/api/journal/sessions/{session_id}", summary="Delete a Recorded Journal Session", dependencies=[Depends(require_instructor)])
async def journal_delete(session_id: str) -> Dict[str, Any]:
    try:
        journal.delete_session(session_id)
    except FileNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except JournalError as e:
        raise HTTPException(status_code=409, detail=str(e))
    except OSError as e:
        logger.exception("Cannot delete journal session %s", session_id)
        raise HTTPException(status_code=500, detail=f"Cannot delete journal session: {e}")
    return {"status": "deleted", "session_id": session_id}


# ================= COMPUTER VISION (YOLO11 RUNWAY SEGMENTATION) =================

class VisionGeometry(BaseModel):
    rows_used: int
    reference_row: int
    centerline_x_px: float
    axis_x_px: float
    width_px: float
    centerline_offset_norm: float
    centerline_tilt_deg: float
    lateral_offset_m: Optional[float] = None
    image_width: int
    image_height: int


class VisionResult(BaseModel):
    """One processed camera frame from the vision client (services/vision-service)."""
    frame_time: float = Field(..., description="Unix time the frame was captured (vision PC clock)")
    detected: bool
    confidence: Optional[float] = Field(None, ge=0.0, le=1.0)
    bbox_norm: Optional[List[float]] = Field(None, min_length=4, max_length=4)
    geometry: Optional[VisionGeometry] = None
    inference_ms: float = Field(..., ge=0.0)
    pipeline_ms: float = Field(..., ge=0.0, description="Capture to result ready, vision PC")
    model: str = Field(..., max_length=200)
    source: str = Field(..., max_length=100)
    axis_x_norm: float = Field(0.0, ge=-1.0, le=1.0)
    runway_width_m: Optional[float] = Field(None, gt=0.0)


@app.post("/api/vision/result", summary="Ingest a Computer-Vision Result", dependencies=[Depends(require_instructor)])
async def vision_result(result: VisionResult) -> Dict[str, Any]:
    if not settings.VISION_ENABLED:
        raise HTTPException(status_code=409, detail="Computer vision is disabled (VISION_ENABLED=false)")
    payload = result.model_dump()
    payload["gateway_time"] = time.time()
    aggregator.ingest_vision(payload)
    journal.on_vision(payload)
    return {"status": "ok", "received": aggregator.vision_count}


@app.get("/api/vision/status", summary="Computer-Vision Stream Status")
async def vision_status() -> Dict[str, Any]:
    return {
        "enabled": settings.VISION_ENABLED,
        "status": aggregator.vision_status() if settings.VISION_ENABLED else "DISABLED",
        "results_received": aggregator.vision_count,
        "seconds_since_result": (
            round(time.time() - aggregator.vision_received_at, 2) if aggregator.latest_vision is not None else None
        ),
        "latest": aggregator.latest_vision,
    }


@app.get("/api/latency", summary="End-to-End Latency Statistics per Connected Screen")
async def latency_summary() -> Dict[str, Any]:
    return latency_monitor.summary()


@app.post("/api/latency/reset", summary="Reset Latency Statistics", dependencies=[Depends(require_instructor)])
async def latency_reset() -> Dict[str, Any]:
    latency_monitor.reset()
    return latency_monitor.summary()


# ================= GARMIN TERRAIN & TOPOGRAPHY ELEVATION TILES =================

TERRARIUM_CACHE_DIR = Path("/app/data/terrarium_cache") if Path("/app").exists() else Path("data/terrarium_cache")
try:
    TERRARIUM_CACHE_DIR.mkdir(parents=True, exist_ok=True)
except Exception:
    pass


@app.get("/api/tiles/terrarium/{z}/{x}/{y}.png", summary="Terrarium Elevation Tiles Proxy")
async def get_terrarium_elevation_tile(z: int, x: int, y: int):
    """
    Proxies and caches Terrarium RGB elevation tiles from AWS Open Data (NASA SRTM elevation model).
    Formula: elevation_meters = (R * 256.0 + G + B / 256.0) - 32768.0.
    Cached on disk and served with immutable browser caching to eliminate CORS issues and maximize performance.
    """
    if z < 0 or z > 16 or x < 0 or y < 0:
        raise HTTPException(status_code=400, detail="Invalid tile coordinates")

    tile_path = TERRARIUM_CACHE_DIR / f"{z}_{x}_{y}.png"
    if tile_path.exists():
        return FileResponse(
            str(tile_path),
            media_type="image/png",
            headers={"Cache-Control": "public, max-age=604800, immutable"},
        )

    upstream_url = f"https://s3.amazonaws.com/elevation-tiles-prod/terrarium/{z}/{x}/{y}.png"
    try:
        async with httpx.AsyncClient(timeout=8.0, headers={"User-Agent": "AT-F3001C-Sim/1.0"}) as client:
            resp = await client.get(upstream_url)
            if resp.status_code == 200:
                try:
                    tile_path.write_bytes(resp.content)
                except Exception as write_err:
                    logger.warning("Failed to cache elevation tile: %s", write_err)
                return Response(
                    content=resp.content,
                    media_type="image/png",
                    headers={"Cache-Control": "public, max-age=604800, immutable"},
                )
            else:
                raise HTTPException(status_code=resp.status_code, detail="Tile not found on elevation server")
    except HTTPException:
        raise
    except Exception as e:
        logger.warning("Terrarium tile proxy fetch error: %s", e)
        raise HTTPException(status_code=502, detail=f"Failed to fetch elevation tile: {e}")


@app.websocket("/ws/telemetry")
async def websocket_telemetry_endpoint(websocket: WebSocket):
    """
    Primary real-time WebSocket channel.
    Streams unified avionics payloads at 20-30 Hz (<50ms latency).
    Supports client ping/pong for ultra-accurate roundtrip latency monitoring.
    """
    # Only a password login identifies the instructor; with no password nobody is marked.
    instructor = auth.session_valid(websocket.cookies.get(auth.COOKIE_NAME), settings.INSTRUCTOR_PASSWORD)
    await ws_manager.connect(websocket, instructor=instructor)
    try:
        while True:
            text = await websocket.receive_text()
            await ws_manager.handle_client_message(websocket, text)
    except WebSocketDisconnect:
        ws_manager.disconnect(websocket)
    except Exception as e:
        logger.debug("WebSocket client exception: %s", e)
        ws_manager.disconnect(websocket)


# Mount static instructor-panel files
static_dir = settings.resolve_static_dir()


@app.get("/charts", summary="Student Dashboard, Charts Tab (read-only)")
@app.get("/student", summary="Student Dashboard (read-only)", include_in_schema=True)
async def student_dashboard() -> FileResponse:
    """
    Read-only web dashboard for student PCs: all flight values (/student) and parameter charts
    (/charts) in one page that switches tabs without reloading.
    Uses the same /ws/telemetry stream as the instructor panel and has no control actions.
    Registered before the static mount at "/", which would otherwise shadow this path.
    """
    page = static_dir / "student.html"
    if not page.is_file():
        raise HTTPException(status_code=404, detail="Student dashboard is not deployed")
    # no-cache: browsers revalidate, so an updated page is picked up on the next reload.
    return FileResponse(page, media_type="text/html", headers={"Cache-Control": "no-cache"})

if static_dir.exists():
    logger.info("Mounting Instructor Panel static directory from: %s", static_dir)
    app.mount("/", StaticFiles(directory=str(static_dir), html=True), name="instructor-panel")
else:
    logger.warning("Static directory not found at: %s. Creating empty placeholder.", static_dir)
    static_dir.mkdir(parents=True, exist_ok=True)
    app.mount("/", StaticFiles(directory=str(static_dir), html=True), name="instructor-panel")


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        "src.main:app",
        host=settings.HOST,
        port=settings.PORT,
        reload=False,
        log_level="info",
    )
