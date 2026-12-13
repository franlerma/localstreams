"""Busca un canal por su nombre en listas M3U externas."""
import asyncio
import difflib
import logging
import re
import time
import unicodedata
from dataclasses import dataclass
from typing import Dict, List, Sequence
from urllib.parse import urljoin

from aiohttp import ClientError, ClientSession, ClientTimeout

from config import COLLECT_CACHE_TTL

logger = logging.getLogger("LocalStreams.playlist")

MAX_PLAYLIST_BYTES = 10 * 1024 * 1024
MAX_CACHED_PLAYLISTS = 20
FETCH_TIMEOUT = 5
# Si la lista no responde se usa la última copia, sin volver a pedirla durante este tiempo
RETRY_AFTER_ERROR = 30

# Las resoluciones bajas exigen la "p": un número suelto puede ser parte del nombre ("Canal 360")
_QUALITY_RE = re.compile(
    r"(?<![a-z0-9])(?:(4320|2160|1440|1080|720)[pi]?(?:50|60)?|(576|540|480|360|240)[pi]"
    r"|(8k|4k|uhd|qhd|fhd|hd|sd))(?![a-z0-9])"
)
_QUALITY_NAMES = {"8k": 4320, "4k": 2160, "uhd": 2160, "qhd": 1440, "fhd": 1080, "hd": 720, "sd": 480}


@dataclass(frozen=True)
class Channel:
    name: str
    url: str
    key: str
    resolution: int  # 0 si el nombre no la indica


def parse_name(name: str) -> tuple[str, int]:
    """
    Separa un nombre en (clave para comparar, resolución). Dos nombres son el mismo canal solo
    si sus claves son iguales: "M+ LaLiga 1080p **" es "m+ LALIGA", pero no "M+ LaLiga 2".
    """
    text = unicodedata.normalize("NFKD", name)
    text = "".join(c for c in text if not unicodedata.combining(c)).casefold()
    resolution = max(
        (int(high or low or _QUALITY_NAMES[label]) for high, low, label in _QUALITY_RE.findall(text)),
        default=0,
    )
    # Solo cuentan letras, números y "+". Entre dos números se deja un separador, para que
    # "Canal 1 2" no sea "Canal 12".
    words = re.findall(r"[^\W_]+|\+", _QUALITY_RE.sub(" ", text))
    key = ""
    for word in words:
        if key and key[-1].isdigit() and word[0].isdigit():
            key += " "
        key += word
    return key, resolution


def parse_playlist(text: str, base_url: str) -> List[Channel]:
    channels = []
    name = None
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("#EXTINF"):
            # Los atributos pueden llevar comas: quitarlos antes de buscar la que precede al nombre
            _, _, name = re.sub(r'[\w-]+="[^"]*"', "", line).partition(",")
        elif line and not line.startswith("#"):
            if name:
                key, resolution = parse_name(name)
                if key:
                    channels.append(Channel(name.strip(), urljoin(base_url, line), key, resolution))
            name = None
    return channels


@dataclass
class _Cached:
    channels: List[Channel]
    refresh_at: float


_cache: Dict[str, _Cached] = {}


async def _get_playlist(session: ClientSession, url: str) -> List[Channel]:
    cached = _cache.get(url)
    if cached and time.monotonic() < cached.refresh_at:
        return cached.channels
    try:
        async with session.get(url, timeout=ClientTimeout(total=FETCH_TIMEOUT)) as response:
            response.raise_for_status()
            body = bytearray()
            async for chunk in response.content.iter_any():
                body += chunk
                if len(body) > MAX_PLAYLIST_BYTES:
                    raise ValueError("lista demasiado grande")
        channels = await asyncio.to_thread(
            lambda: parse_playlist(body.decode("utf-8-sig", errors="replace"), url)
        )
        if not channels:
            raise ValueError("la lista no tiene canales")
    except (ClientError, TimeoutError, ValueError) as e:
        logger.warning(f"No se pudo leer la lista {url}: {e!r}")
        if not cached:
            return []
        cached.refresh_at = time.monotonic() + RETRY_AFTER_ERROR
        return cached.channels

    _cache.pop(url, None)
    while len(_cache) >= MAX_CACHED_PLAYLISTS:
        del _cache[next(iter(_cache))]
    _cache[url] = _Cached(channels, time.monotonic() + COLLECT_CACHE_TTL)
    return channels


async def find_channel(session: ClientSession, url: str, names: Sequence[str]) -> List[Channel]:
    """
    Entradas de la lista que son ese canal, con la mejor resolución primero y, a igualdad, en
    el orden de la lista. `names` son nombres alternativos del mismo canal.
    """
    channels = await _get_playlist(session, url)
    keys = {parse_name(name)[0] for name in names} - {""}
    found = sorted((c for c in channels if c.key in keys), key=lambda c: -c.resolution)
    if channels and not found:
        by_key = {c.key: c.name for c in channels}
        similar = {by_key[m] for k in keys for m in difflib.get_close_matches(k, by_key, n=5)}
        logger.warning(f"Canal {list(names)} no encontrado en {url}. Parecidos: {sorted(similar)}")
    return found
