"""
/play: recibe varias fuentes de un canal y sirve la primera que funcione, en orden.
/collect: busca un canal en una lista M3U externa; sus resultados sirven de fuentes a /play.

La elección se hace al abrir: si el stream se corta después, no se cambia de fuente. Para no
esperar a las fuentes muertas, si una tarda se va abriendo la siguiente a la vez. Si por eso
gana una de menos resolución, las mejores se prueban de fondo para usarlas la próxima vez.

Se recuerda el último ID que funcionó para cada canal: si desaparece de las listas, se usa ese.
"""
import asyncio
import logging
import time
from dataclasses import dataclass, field, replace
from typing import AsyncIterator, Dict, List, Optional, Set, Tuple
from urllib.parse import parse_qs, parse_qsl, urlsplit

from aiohttp import ClientError, ClientSession, ClientTimeout
from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import RedirectResponse, Response

from config import (
    LAST_WORKING_AFTER_SECONDS, PLAY_FAILURE_TTL, PLAY_MAX_PARALLEL, PLAY_PROBE_SECONDS, PLAY_SLOW_SOURCE_TIMEOUT,
    PLAY_SOURCE_MAX_TIMEOUT, PLAY_SOURCE_TIMEOUT, PLAY_STAGGER, PLAY_SUCCESS_TTL
)
from utils import cancel_on_disconnect, parse_quality
from utils.blacklist import blacklist
from utils.last_working import last_working
from utils.mpegts import VideoClock
from utils.playlist import find_channel, parse_name

from . import brightcove, globalmest
from .acestream import open_acestream
from .hls_mux import open_hls_mux
from .streamlink import open_streamlink

router = APIRouter()
logger = logging.getLogger("LocalStreams.play")

http_session: ClientSession = None

# Cada fallo seguido deja la fuente para el final durante más tiempo: 2 min, 10 min y 1 h
FAILURE_STEPS = (1, 5, 30)
MAX_HISTORY = 2000


@dataclass
class History:
    """Cómo le ha ido a una fuente. Los instantes son de time.monotonic()."""
    failures: int = 0  # Seguidos
    worked: bool = False
    last_until: float = 0  # Hasta cuándo se deja para el final
    first_until: float = 0  # Hasta cuándo se empieza por ella

    def succeeded(self):
        now = time.monotonic()
        self.failures, self.worked, self.last_until = 0, True, 0
        # Sin renovar: al caducar se vuelven a probar las mejores
        if self.first_until <= now:
            self.first_until = now + PLAY_SUCCESS_TTL

    def failed(self):
        self.failures += 1
        step = FAILURE_STEPS[min(self.failures, len(FAILURE_STEPS)) - 1]
        self.last_until = time.monotonic() + PLAY_FAILURE_TTL * step
        # Un fallo suelto es normal en P2P; varios seguidos es que ya no funciona
        if self.failures >= len(FAILURE_STEPS):
            self.worked = False

    def priority(self) -> int:
        now = time.monotonic()
        if self.first_until > now and self.failures < 2:
            return 0
        if self.last_until <= now:
            return 1
        return 2 if self.worked else 3


history: Dict["Source", History] = {}

# Un hueco mayor entre datos reinicia la cuenta: un stream parado no cuenta como visto
MAX_DATA_GAP = 10.0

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
    resolution: int = field(default=0, compare=False)  # 0 si no se sabe
    channel: Tuple[str, ...] = field(default=(), compare=False)  # Nombres con que se buscó

    def __str__(self):
        return f"{self.kind}:{dict(self.params)}"


def parse_source(raw: str, quality: Optional[str] = None, resolution: int = 0) -> Optional[Source]:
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
    return Source(kind, tuple(sorted(params.items())), resolution)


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
    searched: Dict[str, None] = {}  # Canales pedidos a collect
    listed = False  # Si alguna lista tiene alguno de ellos
    for raw in src:
        raws = [(raw, 0)]
        channel = ()
        if raw.startswith(("http://", "https://")) and urlsplit(raw).path == COLLECT_PATH:
            recognized = True
            params = parse_qs(urlsplit(raw).query)
            names = params.get("name", [])
            channels = await _collect(params.get("url", [""])[0], names)
            channel = tuple(key for key in (parse_name(n)[0] for n in names) if key)
            searched.update(dict.fromkeys(channel))
            listed = listed or bool(channels)
            raws = [(c.url, c.resolution) for c in channels]
        for item, resolution in raws:
            source = parse_source(item, quality, resolution)
            if not source:
                logger.warning(f"Fuente no reconocida, se ignora: {item[:100]}")
                continue
            recognized = True
            if blacklist.blocks(value for _, value in source.params):
                logger.info(f"Fuente en la lista negra, se ignora: {source}")
            else:
                sources[replace(source, channel=channel)] = None
    if searched and not listed:
        source = _remembered(tuple(searched), quality)
        if source:
            sources.setdefault(source)
    if not recognized:
        raise HTTPException(400, "Ninguna fuente válida")
    return list(sources)


def _remembered(channel: Tuple[str, ...], quality: Optional[str]) -> Optional[Source]:
    """La última fuente que funcionó para un canal que ya no está en las listas."""
    found = last_working.find(channel)
    if not found or blacklist.blocks([found[0]]):
        return None
    stream_id, when = found
    logger.warning(
        f"{', '.join(channel)} no está en las listas; se prueba el último ID que funcionó "
        f"({stream_id[:8]}…, del {time.strftime('%d/%m', time.localtime(when))})"
    )
    # Con los nombres, para que verlo renueve su fecha
    return replace(parse_source(f"acestream:{stream_id}", quality), channel=channel)


async def _remember_if_watched(source: Source, body: AsyncIterator[bytes]) -> AsyncIterator[bytes]:
    """Recuerda la fuente cuando lleva un rato llegando al cliente sin cortes."""
    since = last = None
    saved = False
    async for chunk in body:
        now = time.monotonic()
        if last is None or now - last > MAX_DATA_GAP:
            since = now
        last = now
        if not saved and now - since >= LAST_WORKING_AFTER_SECONDS:
            saved = True
            last_working.remember(source.channel, dict(source.params)["id"].lower())
        yield chunk


def _history(source: Source) -> History:
    if source not in history and len(history) >= MAX_HISTORY:
        del history[next(iter(history))]
    return history.setdefault(source, History())


def _has_worked(source: Source) -> bool:
    return source in history and history[source].worked


def _candidates(sources: List[Source]) -> List[Source]:
    """
    Orden en que probar: la que ha funcionado hace poco, las normales y, al final, las que han
    fallado hace poco. Dentro de cada grupo se respeta el orden recibido.
    """
    return sorted(sources, key=_priority)


def _priority(source: Source) -> int:
    return history[source].priority() if source in history else 1


async def _try(source: Source) -> Optional[Response]:
    """Abre una fuente. Si falla devuelve None."""
    timeout = PLAY_SLOW_SOURCE_TIMEOUT if source.kind in SLOW_KINDS else PLAY_SOURCE_MAX_TIMEOUT
    try:
        return await asyncio.wait_for(_open(source), timeout)
    except asyncio.TimeoutError:
        reason = f"sin respuesta en {timeout:g}s"
    except HTTPException as e:
        reason = e.detail
    except Exception as e:
        reason = repr(e)
    logger.warning(f"Fuente fallida: {source} ({reason})")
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


# Prueba de fondo en curso. Solo hay una, para no acaparar las plazas de AceStream
_probing: Optional[asyncio.Task] = None


def _stop_probing():
    global _probing
    if _probing:
        _probing.cancel()
        _probing = None


def _probe_better(winner: Source, opening: Dict[asyncio.Task, Source], waiting: List[Source]):
    """
    Sigue probando las fuentes de más resolución que la elegida, para usarlas la próxima vez.
    Saca de `opening` las que se queda.
    """
    global _probing

    def is_better(source: Source) -> bool:
        return source.kind == "acestream" and 0 < winner.resolution < source.resolution

    if PLAY_PROBE_SECONDS <= 0:
        return
    better = {task: source for task, source in opening.items() if is_better(source)}
    for task in better:
        del opening[task]
    # Las que han fallado hace poco no merecen otra prueba todavía
    untried = [s for s in waiting if is_better(s) and _priority(s) < 2]
    for source in untried[:max(0, PLAY_MAX_PARALLEL - 1 - len(better))]:
        better[asyncio.create_task(_try(source))] = source
    if better:
        _probing = asyncio.create_task(_probe(better))


async def _probe(better: Dict[asyncio.Task, Source]):
    """Deja como preferida la primera que dé vídeo a buen ritmo."""
    async def check(task: asyncio.Task, source: Source) -> bool:
        response = await task
        seconds = await _video_seconds(response) if response else 0
        good = seconds >= PLAY_PROBE_SECONDS
        if good:
            _history(source).succeeded()
        else:
            _history(source).failed()
        logger.info(
            f"Prueba de fondo: {source} ({source.resolution}p) da {seconds:.1f} s de vídeo en "
            f"{PLAY_PROBE_SECONDS:g} s, {'será la preferida' if good else 'se descarta'}"
        )
        return good

    checks = [asyncio.create_task(check(*item)) for item in better.items()]
    try:
        for result in asyncio.as_completed(checks):
            if await result:
                break
    finally:
        for check_task in checks:
            check_task.cancel()
        for task in better:
            _abandon(task)


async def _video_seconds(response: Response) -> float:
    """Segundos de vídeo recibidos en PLAY_PROBE_SECONDS. Una fuente sana da más, por el buffer."""
    clock = VideoClock()
    try:
        async with asyncio.timeout(PLAY_PROBE_SECONDS):
            async for chunk in response.body_iterator:
                clock.feed(chunk)
        return 0  # Se ha cortado
    except TimeoutError:
        return clock.seconds


async def _open_first(sources: List[Source]) -> Response:
    """
    Abre las fuentes en orden y devuelve la primera que dé vídeo. La siguiente se lanza cuando
    una falla, o cuando pasan PLAY_STAGGER segundos sin respuesta. Si falla una que ya había
    funcionado se reintenta una vez: en P2P suele ser un peer que se ha ido.

    Con todos los huecos ocupados y otra fuente esperando, la que lleve PLAY_SOURCE_TIMEOUT
    segundos sin respuesta deja su sitio, salvo que ya haya funcionado antes.
    """
    _stop_probing()  # Lo que se va a ver tiene prioridad
    retried: Set[Source] = set()
    waiting = _candidates(sources)
    opening: Dict[asyncio.Task, Source] = {}
    give_way: Dict[asyncio.Task, float] = {}  # Instante en que cada una puede perder su sitio
    loop = asyncio.get_running_loop()
    next_launch = loop.time()
    try:
        while waiting or opening:
            can_launch = bool(waiting) and len(opening) < PLAY_MAX_PARALLEL
            if can_launch and (not opening or loop.time() >= next_launch):
                source = waiting.pop(0)
                task = asyncio.create_task(_try(source))
                opening[task] = source
                if source.kind not in SLOW_KINDS and not _has_worked(source):
                    give_way[task] = loop.time() + PLAY_SOURCE_TIMEOUT
                next_launch = loop.time() + PLAY_STAGGER
                # Que una peor no se adelante a una buena conocida por arrancar algo antes
                if _priority(source) == 0 and waiting and 0 < waiting[0].resolution < source.resolution:
                    next_launch += PLAY_STAGGER
                continue

            wake_up = None
            if can_launch:
                wake_up = next_launch
            elif waiting:
                wake_up = min((give_way[t] for t in opening if t in give_way), default=None)
            timeout = None if wake_up is None else max(0, wake_up - loop.time())
            done, _ = await asyncio.wait(
                opening, timeout=timeout, return_when=asyncio.FIRST_COMPLETED
            )
            if not done and waiting and not can_launch:
                task = min((t for t in opening if t in give_way), key=give_way.get)
                source = opening.pop(task)
                logger.warning(f"Fuente fallida: {source} (deja sitio a otra)")
                _history(source).failed()
                _abandon(task)
                await asyncio.wait([task], timeout=1)  # Libera su plaza antes de abrir otra
                next_launch = loop.time()
                continue
            # En orden de lanzamiento: si acaban a la vez, gana la preferida
            for task in [t for t in opening if t.done()]:
                source = opening[task]
                response = task.result()
                del opening[task]
                if response is not None:
                    _history(source).succeeded()
                    logger.info(f"Fuente elegida: {source}")
                    _probe_better(source, opening, waiting)
                    if source.kind == "acestream" and source.channel:
                        response.body_iterator = _remember_if_watched(source, response.body_iterator)
                    return response
                if _has_worked(source) and source not in retried:
                    logger.info(f"Reintentando una fuente que funcionaba: {source}")
                    retried.add(source)
                    waiting.insert(0, source)
                else:
                    _history(source).failed()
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
