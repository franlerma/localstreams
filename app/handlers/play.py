"""
/play: recibe varias fuentes de un canal y sirve la primera que funcione, en orden.

La elección se hace al abrir: si el stream se corta después, no se cambia de fuente.
"""
import asyncio
import logging
import time
from dataclasses import dataclass
from typing import Dict, List, Optional
from urllib.parse import parse_qsl, urlsplit

from aiohttp import ClientError, ClientSession, ClientTimeout
from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import RedirectResponse, Response

from config import PLAY_FAILURE_TTL, PLAY_SLOW_SOURCE_TIMEOUT, PLAY_SOURCE_TIMEOUT
from utils import cancel_on_disconnect, parse_quality

from . import brightcove, globalmest
from .acestream import open_acestream
from .hls_mux import open_hls_mux
from .streamlink import open_streamlink

router = APIRouter()
logger = logging.getLogger("LocalStreams.play")

http_session: ClientSession = None

# Fuentes que han fallado hace poco: {fuente: instante en que se vuelve a probar}
failures: Dict["Source", float] = {}

# Parámetro principal de cada tipo en la forma corta "tipo:valor"
SHORT_FORMS = {
    "streamlink": "url",
    "acestream": "id",
    "brightcove": "url",
    "globalmest": "url",
}

# Endpoints propios, para aceptar como fuente la URL que generan las demás macros
LOCAL_PATHS = {
    "/streamlink/video": "streamlink",
    "/acestream/video": "acestream",
    "/brightcove/extract": "brightcove",
    "/globalmest/extract": "globalmest",
    "/hls/mux": "hls",
}

SLOW_KINDS = {"acestream", "brightcove", "globalmest"}


def set_http_session(session: ClientSession):
    global http_session
    http_session = session


@dataclass(frozen=True)
class Source:
    kind: str
    params: tuple

    def __str__(self):
        return f"{self.kind}:{dict(self.params)}"


def parse_source(raw: str, quality: Optional[str] = None) -> Optional[Source]:
    """
    Formas admitidas:
    - "tipo:valor", p. ej. "acestream:<id>"
    - la URL de un endpoint propio, tal como la genera otra macro
    - cualquier otra URL http(s), que se sirve con una redirección
    """
    raw = raw.strip()
    kind, _, value = raw.partition(":")
    if kind in SHORT_FORMS and value:
        params = {SHORT_FORMS[kind]: value}
    elif kind in ("http", "https"):
        parts = urlsplit(raw)
        kind = LOCAL_PATHS.get(parts.path, "direct")
        params = {"url": raw} if kind == "direct" else dict(parse_qsl(parts.query))
    else:
        return None
    if quality:
        params.setdefault("quality", quality)
    return Source(kind, tuple(sorted(params.items())))


async def _responds(url: str) -> bool:
    try:
        async with http_session.get(url, timeout=ClientTimeout(total=5)) as response:
            return response.status < 400
    except (ClientError, TimeoutError, ValueError) as e:
        logger.debug(f"{url[:100]} no responde: {e!r}")
        return False


async def _redirect(url: str) -> Response:
    if not await _responds(url):
        raise HTTPException(502, "La URL del stream no responde")
    return RedirectResponse(url)


async def _open_extracted(module, page_url: Optional[str], *args) -> Response:
    """Fuentes que obtienen la URL del stream de una página web (Brightcove, GlobalMEST)."""
    if not page_url or not page_url.startswith(("http://", "https://")):
        raise HTTPException(400, "URL inválida")
    stream_url = await module.get_stream_url(page_url, *args)
    try:
        if stream_url.startswith("/hls/mux?"):
            params = dict(parse_qsl(urlsplit(stream_url).query))
            return await open_hls_mux(params.get("video"), params.get("audio"))
        return await _redirect(stream_url)
    except HTTPException:
        # La URL puede venir de la cache y haber caducado: resolverla de nuevo la próxima vez
        module.cache.pop(page_url, None)
        raise


async def _open(source: Source) -> Response:
    params = dict(source.params)
    quality = params.get("quality")
    if source.kind == "streamlink":
        return await open_streamlink(params.get("url"), quality)
    if source.kind == "acestream":
        return await open_acestream(params.get("id"), quality)
    if source.kind == "hls":
        return await open_hls_mux(params.get("video"), params.get("audio"))
    if source.kind == "brightcove":
        return await _open_extracted(brightcove, params.get("url"))
    if source.kind == "globalmest":
        # Solo admite unas calidades fijas; con otra se usa la suya por defecto
        supported = (quality or "").replace("p", "") in globalmest.QUALITY_BITRATE
        return await _open_extracted(globalmest, params.get("url"), *([quality] if supported else []))
    return await _redirect(params["url"])


def _candidates(sources: List[Source]) -> List[Source]:
    """Quita las que han fallado hace poco, salvo que no quede ninguna otra."""
    now = time.monotonic()
    for source in [s for s, retry_at in failures.items() if retry_at <= now]:
        del failures[source]
    return [s for s in sources if s not in failures] or sources


@router.get("/play")
async def play(
    request: Request,
    src: List[str] = Query(..., description="Fuentes por orden de preferencia"),
    quality: Optional[str] = Query(None, description="Calidad para las fuentes que no indiquen la suya"),
):
    parse_quality(quality)  # Una calidad inválida es un error de la petición, no de las fuentes

    sources = []
    for raw in src:
        source = parse_source(raw, quality)
        if source:
            sources.append(source)
        else:
            logger.warning(f"Fuente no reconocida, se ignora: {raw[:100]}")
    if not sources:
        raise HTTPException(400, "Ninguna fuente válida")

    return await cancel_on_disconnect(request, _open_first(sources))


async def _open_first(sources: List[Source]) -> Response:
    for source in _candidates(sources):
        timeout = PLAY_SLOW_SOURCE_TIMEOUT if source.kind in SLOW_KINDS else PLAY_SOURCE_TIMEOUT
        try:
            response = await asyncio.wait_for(_open(source), timeout)
        except asyncio.TimeoutError:
            reason = f"sin respuesta en {timeout:g}s"
        except HTTPException as e:
            reason = e.detail
        except Exception as e:
            reason = repr(e)
        else:
            failures.pop(source, None)
            logger.info(f"Fuente elegida: {source}")
            return response
        failures[source] = time.monotonic() + PLAY_FAILURE_TTL
        logger.warning(f"Fuente descartada: {source} ({reason})")

    raise HTTPException(502, "Ninguna fuente disponible")
