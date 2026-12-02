"""
Instructor page access by password (INSTRUCTOR_PASSWORD on the server).

A successful login sets a cookie "<expiry>.<hmac>" signed with the password itself, so the
session survives gateway restarts, needs no server-side store, and every session becomes
invalid as soon as the password in .env is changed.
"""

from __future__ import annotations

import hashlib
import hmac
import time
from typing import Optional

COOKIE_NAME = "atf_instructor"
# Instrument screens open without a password (index.html?view=...): tablets, and the student page
# that embeds them (view=all is the four-panel overview). Everything they can do is read-only;
# instructor-only tabs are hidden there and their endpoints are guarded separately.
TABLET_VIEWS = frozenset({"all", "pfd", "nd", "standby", "engine", "copilot"})


def _signature(password: str, expires: int) -> str:
    return hmac.new(password.encode("utf-8"), f"atf3001c-instructor:{expires}".encode(), hashlib.sha256).hexdigest()


def make_session(password: str, lifetime_sec: float, now: Optional[float] = None) -> str:
    expires = int((time.time() if now is None else now) + lifetime_sec)
    return f"{expires}.{_signature(password, expires)}"


def session_valid(cookie: Optional[str], password: str, now: Optional[float] = None) -> bool:
    if not cookie or not password:
        return False
    expires_text, _, signature = cookie.partition(".")
    if not expires_text.isdigit() or not signature:
        return False
    expires = int(expires_text)
    if expires < (time.time() if now is None else now):
        return False
    return hmac.compare_digest(signature, _signature(password, expires))


def password_matches(candidate: str, password: str) -> bool:
    return bool(password) and hmac.compare_digest(candidate.encode("utf-8"), password.encode("utf-8"))


def safe_next(target: Optional[str]) -> str:
    """Only same-site paths are allowed after login (no open redirect)."""
    if not target or not target.startswith("/") or target.startswith("//") or "\\" in target:
        return "/"
    return target
