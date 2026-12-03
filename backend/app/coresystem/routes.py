"""Halaman TV Core System dan API-nya. Publik (tanpa login), hanya baca."""
from typing import Optional

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, RedirectResponse

from app.coresystem import service

router = APIRouter(prefix="/dashboard/coresystem", tags=["Core System Dashboard"])
_NO_STORE = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}
_MAX_MS = 4102444800000            # sebelum tahun 2100
_MAX_SPAN = 6 * 366 * 86400000     # enam tahun


@router.get("", include_in_schema=False)
def redirect_to_slash():
    # index.html memanggil api/data secara relatif, jadi alamatnya harus diakhiri garis miring.
    return RedirectResponse("/dashboard/coresystem/", status_code=308)


@router.get("/", include_in_schema=False)
def page():
    return FileResponse(service.INDEX_FILE, media_type="text/html; charset=utf-8", headers=_NO_STORE)


@router.get("/api/data")
def data():
    return JSONResponse(service.payload(), headers=_NO_STORE)


@router.get("/api/trend")
def trend(
    start: int = Query(..., alias="from", gt=0, lt=_MAX_MS),
    end: int = Query(..., alias="to", gt=0, lt=_MAX_MS),
    cstart: Optional[int] = Query(None, alias="cfrom", gt=0, lt=_MAX_MS),
    cend: Optional[int] = Query(None, alias="cto", gt=0, lt=_MAX_MS),
):
    if end < start or end - start > _MAX_SPAN or (cstart is None) != (cend is None) or \
            (cstart is not None and cend < cstart):
        raise HTTPException(status_code=400, detail="parameter tidak valid")
    result = service.trend(start, end, cstart, cend)
    if result is None:
        raise HTTPException(status_code=503, detail="pengumpul data Core System tidak aktif")
    return JSONResponse(result, headers=_NO_STORE)


@router.get("/healthz", include_in_schema=False)
def healthz():
    return PlainTextResponse("ok", headers=_NO_STORE)
