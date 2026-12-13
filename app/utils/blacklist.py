"""IDs de AceStream que /play no debe usar nunca, leídos de un archivo de texto."""
import logging
import re
import time
from pathlib import Path
from typing import FrozenSet, Iterable, Optional

from config import BLACKLIST_FILE, BLACKLIST_REFRESH_SECONDS

logger = logging.getLogger("LocalStreams.blacklist")

_ID_RE = re.compile(r"(?<![0-9a-z])[0-9a-f]{40}(?![0-9a-z])")


def parse_blacklist(text: str) -> FrozenSet[str]:
    """Un ID por línea. Lo que sigue a # es un comentario."""
    ids = set()
    for number, line in enumerate(text.splitlines(), 1):
        entry = line.partition("#")[0].strip().lower()
        if _ID_RE.fullmatch(entry):
            ids.add(entry)
        elif entry:
            logger.warning(f"Lista negra, línea {number}: ID no válido, se ignora: {entry[:60]}")
    return frozenset(ids)


class Blacklist:
    """
    Mantiene los IDs en memoria. Cada `refresh` segundos como mucho mira si el archivo ha
    cambiado, y solo entonces lo vuelve a leer.
    """

    def __init__(self, path: str, refresh: float):
        self._path = Path(path)
        self._refresh = refresh
        self._ids: FrozenSet[str] = frozenset()
        self._version: Optional[tuple] = None
        self._next_check = 0.0

    def _update(self):
        now = time.monotonic()
        if now < self._next_check:
            return
        self._next_check = now + self._refresh
        try:
            stat = self._path.stat()
            version = (stat.st_mtime_ns, stat.st_size, stat.st_ino)
            if version == self._version:
                return
            ids = parse_blacklist(self._path.read_text("utf-8-sig", errors="replace"))
        except FileNotFoundError:
            ids, version = frozenset(), None
        except OSError as e:
            # Mejor una lista antigua que ninguna
            logger.error(f"No se pudo leer la lista negra, se mantiene la anterior: {e}")
            return
        if ids != self._ids:
            logger.info(f"Lista negra actualizada: {len(ids)} IDs")
        self._ids, self._version = ids, version

    def blocks(self, values: Iterable[str]) -> bool:
        """Si alguno de los valores (un ID o una URL) contiene un ID bloqueado."""
        self._update()
        return any(i in self._ids for value in values for i in _ID_RE.findall(value.lower()))


blacklist = Blacklist(BLACKLIST_FILE, BLACKLIST_REFRESH_SECONDS)
