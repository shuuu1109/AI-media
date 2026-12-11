"""Small helpers shared by routers."""

from __future__ import annotations

from urllib.parse import quote

from fastapi.responses import RedirectResponse


def back(path: str, message: str = "", error: bool = False) -> RedirectResponse:
    if message:
        sep = "&" if "?" in path else "?"
        path = f"{path}{sep}{'err' if error else 'msg'}={quote(message[:300])}"
    return RedirectResponse(path, status_code=303)
