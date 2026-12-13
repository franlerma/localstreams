"""
/play: recibe varias fuentes de un canal y sirve la primera que funcione, en orden.
/collect: busca un canal en una lista M3U externa; sus resultados sirven de fuentes a /play.

La elección se hace al abrir: si el stream se corta después, no se cambia de fuente. Para no
esperar a las fuentes muertas, si una tarda se va abriendo la siguiente a la vez.
"""
import asyncio
import logging
import time
from dataclasses import dataclass
from typing import Dict, List, Optional, Set
from urllib.parse import parse_qs, parse_qsl, urlsplit

from aiohttp import ClientError, ClientSession, ClientTimeout
from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import RedirectResponse, Response

from config import (
    PLAY_FAILURE_TTL, PLAY_MAX_PARALLEL, PLAY_SLOW_SOURCE_TIMEOUT, PLAY_SOURCE_TIMEOUT,
    PLAY_STAGGER, PLAY_SUCCESS_TTL
)
from utils import cancel_on_disconnect, parse_quality
from utils.blacklist import blacklist
from utils.playlist import find_channel

from . import brightcove, globalmest
from .acestream import open_acestream
from .hls_mux import open_hls_mux
from .streamlink import open_streamlink

router = APIRouter()
logger = logging.getLogger("LocalStreams.play")

http_session: ClientSession = None

# Fuentes que han fallado hace poco: {fuente: instante en que se vuelve a probar}
failures: Dict["Source", float] = {}

# Fuentes elegidas hace poco, que se prueban antes: {fuente: instante en que deja de preferirse}
successes: Dict["Source", float] = {}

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

COLLECT_PATH = "/collect"

SLOW_KINDS = {"brightcove", "globalmest"}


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


async def _expand(src: List[str], quality: Optional[str]) -> List[Source]:
    """Convierte los parámetros en fuentes, sin repetir. Las de collect se buscan en su lista."""
    sources: Dict[Source, None] = {}
    recognized = False
    for raw in src:
        raws = [raw]
        if raw.startswith(("http://", "https://")) and urlsplit(raw).path == COLLECT_PATH:
            recognized = True
            params = parse_qs(urlsplit(raw).query)
            raws = [c.url for c in await _collect(params.get("url", [""])[0], params.get("name", []))]
        for item in raws:
            source = parse_source(item, quality)
            if not source:
                logger.warning(f"Fuente no reconocida, se ignora: {item[:100]}")
                continue
            recognized = True
            if blacklist.blocks(value for _, value in source.params):
                logger.info(f"Fuente en la lista negra, se ignora: {source}")
            else:
                sources[source] = None
    if not recognized:
        raise HTTPException(400, "Ninguna fuente válida")
    return list(sources)


def _candidates(sources: List[Source]) -> List[Source]:
    """
    Orden en que probar: primero las que han funcionado hace poco. Las que han fallado hace
    poco se quitan, salvo que no quede ninguna otra.
    """
    now = time.monotonic()
    for memory in (failures, successes):
        for source in [s for s, expires in memory.items() if expires <= now]:
            del memory[source]
    candidates = [s for s in sources if s not in failures] or sources
    return sorted(candidates, key=lambda s: s not in successes)


async def _try(source: Source) -> Optional[Response]:
    """Abre una fuente. Si falla lo anota y devuelve None."""
    timeout = PLAY_SLOW_SOURCE_TIMEOUT if source.kind in SLOW_KINDS else PLAY_SOURCE_TIMEOUT
    try:
        return await asyncio.wait_for(_open(source), timeout)
    except asyncio.TimeoutError:
        reason = f"sin respuesta en {timeout:g}s"
    except HTTPException as e:
        reason = e.detail
    except Exception as e:
        reason = repr(e)
    failures[source] = time.monotonic() + PLAY_FAILURE_TTL
    successes.pop(source, None)
    logger.warning(f"Fuente descartada: {source} ({reason})")
    return None


# Referencias a las fuentes perdedoras mientras terminan de cerrarse
_closing: Set[asyncio.Task] = set()


def _abandon(task: asyncio.Task):
    """Cancela una fuente que ya no hace falta, sin esperarla. Si llegó a abrirse, la cierra."""
    def close(done: asyncio.Task):
        _closing.discard(done)
        if not done.cancelled() and not done.exception() and hasattr(done.result(), "release"):
            done.result().release()

    _closing.add(task)
    task.add_done_callback(close)
    task.cancel()


async def _open_first(sources: List[Source]) -> Response:
    """
    Abre las fuentes en orden y devuelve la primera que dé vídeo. La siguiente se lanza cuando
    una falla, o cuando pasan PLAY_STAGGER segundos sin respuesta.
    """
    waiting = _candidates(sources)
    opening: Dict[asyncio.Task, Source] = {}
    loop = asyncio.get_running_loop()
    next_launch = loop.time()
    try:
        while waiting or opening:
            can_launch = bool(waiting) and len(opening) < PLAY_MAX_PARALLEL
            if can_launch and (not opening or loop.time() >= next_launch):
                source = waiting.pop(0)
                opening[asyncio.create_task(_try(source))] = source
                next_launch = loop.time() + PLAY_STAGGER
                continue

            timeout = max(0, next_launch - loop.time()) if can_launch else None
            await asyncio.wait(opening, timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
            # En orden de lanzamiento: si acaban a la vez, gana la preferida
            for task in [t for t in opening if t.done()]:
                source = opening[task]
                response = task.result()
                del opening[task]
                if response is not None:
                    failures.pop(source, None)
                    # Sin renovar: al caducar se vuelven a probar las mejores
                    successes.setdefault(source, time.monotonic() + PLAY_SUCCESS_TTL)
                    logger.info(f"Fuente elegida: {source}")
                    return response
                next_launch = loop.time()
    finally:
        for task in opening:
            _abandon(task)

    raise HTTPException(502, "Ninguna fuente disponible")


async def _play(src: List[str], quality: Optional[str]) -> Response:
    return await _open_first(await _expand(src, quality))


@router.get("/play")
async def play(
    request: Request,
    src: List[str] = Query(..., description="Fuentes por orden de preferencia"),
    quality: Optional[str] = Query(None, description="Calidad para las fuentes que no indiquen la suya"),
):
    parse_quality(quality)  # Una calidad inválida es un error de la petición, no de las fuentes
    return await cancel_on_disconnect(request, _play(src, quality))


async def _collect(url: str, names: List[str]):
    if not url.startswith(("http://", "https://")) or not names:
        raise HTTPException(400, "collect necesita la URL de una lista y el nombre del canal")
    return await find_channel(http_session, url, names)


@router.get(COLLECT_PATH)
async def collect(
    url: str = Query(..., description="URL de la lista M3U"),
    name: List[str] = Query(..., description="Nombre del canal; se puede repetir con alternativas"),
):
    """
    Fuentes del canal, en el orden en que las usaría /play. Sirve para comprobar qué encuentra
    un nombre; las bloqueadas están en la lista negra y /play no las usa.
    """
    return [
        {"name": c.name, "resolution": c.resolution or None, "url": c.url,
         "blocked": blacklist.blocks([c.url])}
        for c in await _collect(url, name)
    ]
