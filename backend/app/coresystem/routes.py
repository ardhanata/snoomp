"""Halaman TV Core System dan API-nya. Publik (tanpa login), hanya baca."""
import gzip
import json
import os
from typing import Optional

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import FileResponse, PlainTextResponse, RedirectResponse, Response

from app.coresystem import service
from app.coresystem.engine import ASSET_CACHE, ASSET_TYPES, asset_path

router = APIRouter(prefix="/dashboard/coresystem", tags=["Core System Dashboard"])
_NO_STORE = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}
_MAX_MS = 4102444800000            # sebelum tahun 2100
_MAX_SPAN = 6 * 366 * 86400000     # enam tahun


@router.get("", include_in_schema=False)
def redirect_to_slash():
    # index.html memanggil api/data secara relatif, jadi alamatnya harus diakhiri garis miring.
    return RedirectResponse("/dashboard/coresystem/", status_code=308)


def _json(request: Request, value):
    """JSON dikompres gzip bila browser mendukung; data layar ini berulang dan mengecil jauh."""
    body = json.dumps(value, separators=(",", ":")).encode()
    headers = dict(_NO_STORE)
    if len(body) > 1024 and "gzip" in request.headers.get("accept-encoding", ""):
        body = gzip.compress(body, 5)
        headers.update({"Content-Encoding": "gzip", "Vary": "Accept-Encoding"})
    return Response(body, media_type="application/json", headers=headers)


@router.get("/", include_in_schema=False)
def page(request: Request):
    # Halaman kecil; browser boleh menyimpannya tetapi selalu bertanya dulu apakah ada versi baru.
    stat = os.stat(service.INDEX_FILE)
    etag = f'"{stat.st_mtime_ns:x}-{stat.st_size:x}"'
    headers = {"Cache-Control": "no-cache", "ETag": etag, "X-Content-Type-Options": "nosniff"}
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers=headers)
    return FileResponse(service.INDEX_FILE, media_type="text/html; charset=utf-8", headers=headers)


@router.get("/assets/{name}", include_in_schema=False)
def asset(name: str):
    path = asset_path(name, service.ASSETS_DIR)
    if path is None:
        raise HTTPException(status_code=404)
    return FileResponse(path, media_type=ASSET_TYPES[name.rsplit(".", 1)[1]],
                        headers={"Cache-Control": ASSET_CACHE, "X-Content-Type-Options": "nosniff"})


@router.get("/api/data")
def data(request: Request, since: Optional[int] = Query(None, ge=0, lt=_MAX_MS)):
    return _json(request, service.payload(since))


@router.get("/api/trend")
def trend(
    request: Request,
    start: int = Query(..., alias="from", gt=0, lt=_MAX_MS),
    end: int = Query(..., alias="to", gt=0, lt=_MAX_MS),
    cstart: Optional[int] = Query(None, alias="cfrom", gt=0, lt=_MAX_MS),
    cend: Optional[int] = Query(None, alias="cto", gt=0, lt=_MAX_MS),
):
    if (end < start or end - start > _MAX_SPAN or (cstart is None) != (cend is None)
            or (cstart is not None and cend is not None and (cend < cstart or cend - cstart > _MAX_SPAN))):
        raise HTTPException(status_code=400, detail="parameter tidak valid")
    result = service.trend(start, end, cstart, cend)
    if result is None:
        raise HTTPException(status_code=503, detail="pengumpul data Core System tidak aktif")
    return _json(request, result)


@router.get("/healthz", include_in_schema=False)
def healthz():
    return PlainTextResponse("ok", headers=_NO_STORE)
