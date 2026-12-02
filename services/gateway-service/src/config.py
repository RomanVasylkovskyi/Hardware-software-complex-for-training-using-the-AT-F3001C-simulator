"""
Configuration settings for the Gateway Aggregator Service.
Loaded from environment variables with sensible defaults.
"""

import os
from pathlib import Path
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    # Service host & port
    HOST: str = "0.0.0.0"
    PORT: int = 8000

    # Upstream Microservice Endpoints matching server.py definitions
    TELEMETRY_WS_URL: str = "ws://telemetry-service:8001/ws/telemetry"
    TELEMETRY_HTTP_URL: str = "http://telemetry-service:8001"


    ANALYTICS_WS_URL: str = "ws://analytics-service:8003/ws/analytics"
    ANALYTICS_HTTP_URL: str = "http://analytics-service:8003"

    # Streaming and timing parameters.
    # Clients get a payload as soon as new upstream data arrives, at most BROADCAST_RATE_HZ
    # times per second, and at least every BROADCAST_HEARTBEAT_SEC (status refresh).
    BROADCAST_RATE_HZ: float = 30.0
    BROADCAST_HEARTBEAT_SEC: float = 0.25
    HEARTBEAT_TIMEOUT_SEC: float = 1.2  # Max seconds before marking upstream as OFFLINE
    RECONNECT_DELAY_SEC: float = 1.5
    ANALYTICS_QUEUE_SIZE: int = 500

    # Shared secret for control endpoints (replay start/stop/upload, live mode).
    # Empty = control endpoints are open (development only; a warning is logged).
    INSTRUCTOR_TOKEN: str = ""
    # Password for the instructor page (login form). Empty = the page is open (a warning is logged).
    # A valid login also authorizes the control endpoints, so the browser needs no token.
    INSTRUCTOR_PASSWORD: str = ""
    INSTRUCTOR_SESSION_HOURS: float = 12.0

    # Static Web Client Path
    STATIC_DIR: str = ""

    # Airport reference defaults
    AIRPORT_ICAO: str = "UKLL"
    RUNWAY_IDENT: str = "13"

    # Flight journal (CSV sessions). Empty dir = /app/data/journal in Docker, <repo>/data/journal locally.
    JOURNAL_DIR: str = ""
    JOURNAL_MAX_RATE_HZ: float = 50.0  # telemetry rows per second at most; 0 = every fresh frame
    AIRCRAFT_LABEL: str = "Default C172SP G1000 (X-Plane 11)"

    # Computer vision (YOLO11 runway segmentation). The vision client runs on the X-Plane PC and
    # posts results to /api/vision/result. Disabled = no "vision" field in the stream at all.
    VISION_ENABLED: bool = False
    VISION_STALE_SEC: float = 1.0  # older results are dropped (null), never shown as current

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore"
    )

    def resolve_static_dir(self) -> Path:
        """Resolve the path to the instructor-panel static files."""
        if self.STATIC_DIR:
            p = Path(self.STATIC_DIR)
            if p.exists():
                return p

        # Check Docker standard path
        docker_path = Path("/app/clients/instructor-panel")
        if docker_path.exists():
            return docker_path

        # Check repo relative path: ../../clients/instructor-panel
        current_dir = Path(__file__).resolve().parent
        repo_root = current_dir.parent.parent.parent
        repo_client = repo_root / "clients" / "instructor-panel"
        if repo_client.exists():
            return repo_client

        # Local fallback to sibling directory
        sibling_client = current_dir.parent.parent / "clients" / "instructor-panel"
        if sibling_client.exists():
            return sibling_client

        return repo_client

    def resolve_journal_dir(self) -> Path:
        """Directory that holds flight journal sessions (created on first recording)."""
        if self.JOURNAL_DIR:
            return Path(self.JOURNAL_DIR)
        if Path("/app").exists():
            return Path("/app/data/journal")
        repo_root = Path(__file__).resolve().parent.parent.parent.parent
        return repo_root / "data" / "journal"


settings = Settings()
