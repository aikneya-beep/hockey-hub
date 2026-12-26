"""One-way, parameter-free navigation to the owner's private ChatGPT Site."""
import os
import re

from starlette.responses import JSONResponse, RedirectResponse

_TABS = {
    "/my-hockey": "",
    "/my-hockey/environment": "environment",
    "/my-hockey/closet": "closet",
    "/my-hockey/memory": "memory",
    "/my-hockey/archive": "archive",
    "/login": "",
    "/setup": "",
}
_HEADERS = {"Cache-Control": "private, no-store", "Referrer-Policy": "no-referrer"}


def journal_url() -> str:
    value = os.getenv("HOCKEY_JOURNAL_URL", "").strip().rstrip("/")
    if not re.fullmatch(r"https://(?:[a-z0-9][a-z0-9-]*\.)+chatgpt\.site", value):
        return ""
    return value


def private_navigation(request):
    """Do not proxy form submissions, old links to images, URL queries or session data."""
    url = journal_url()
    if not url:
        return None
    path = request.scope["path"].rstrip("/")
    if request.method in {"GET", "HEAD"} and path in _TABS:
        tab = _TABS[path]
        target = url + "/" + ("?tab=" + tab if tab else "")
        return RedirectResponse(target, status_code=303, headers=_HEADERS)
    if path in _TABS or path.startswith(("/my-hockey/", "/api/v1/personal-hockey")):
        return JSONResponse(
            {"detail": "Открой «Мой хоккей» и продолжи в личном дневнике."},
            status_code=410,
            headers=_HEADERS,
        )
    return None
