from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel

from src.auth.dependencies import CurrentUser, get_current_user

router = APIRouter(prefix="/print", tags=["print"])

_BACKEND = Path(__file__).resolve().parents[2]
_MAX_HTML = 6 * 1024 * 1024


class PdfIn(BaseModel):
    html: str


@router.get("/pdf")
def pdf_available(current: CurrentUser = Depends(get_current_user)) -> dict:
    return {"available": importlib.util.find_spec("weasyprint") is not None}


@router.post("/pdf")
def render_pdf(body: PdfIn, current: CurrentUser = Depends(get_current_user)) -> Response:
    if importlib.util.find_spec("weasyprint") is None:
        raise HTTPException(503, {"code": "pdf_unavailable", "message": "خدمة PDF غير متاحة."})
    data = body.html.encode("utf-8")
    if len(data) > _MAX_HTML:
        raise HTTPException(413, {"code": "too_large", "message": "المستند أكبر من المسموح."})
    try:
        done = subprocess.run(
            [sys.executable, "-m", "src.lib.pdf_render"], input=data, capture_output=True,
            cwd=_BACKEND, timeout=60, check=False)
    except subprocess.TimeoutExpired as exc:
        raise HTTPException(504, {"code": "pdf_timeout", "message": "تعذر تجهيز الملف."}) from exc
    if done.returncode != 0 or not done.stdout.startswith(b"%PDF"):
        raise HTTPException(500, {"code": "pdf_failed", "message": "تعذر تجهيز الملف."})
    return Response(content=done.stdout, media_type="application/pdf")
