"""Último ID de AceStream que funcionó para cada canal, guardado en disco."""
import json
import logging
import os
import time
from pathlib import Path
from typing import Dict, Iterable, Optional, Tuple

from config import LAST_WORKING_FILE, LAST_WORKING_TTL_DAYS

logger = logging.getLogger("LocalStreams.last_working")

DAY = 86_400


class LastWorking:
    """
    Guarda, por nombre de canal, el ID y el día en que funcionó. Si no se puede escribir el
    archivo sigue funcionando en memoria, hasta el siguiente reinicio.
    """

    def __init__(self, path: str, ttl_days: float):
        self._path = Path(path)
        self._ttl = ttl_days * DAY
        self._entries: Dict[str, dict] = {}
        self._load()

    def _load(self):
        try:
            data = json.loads(self._path.read_text("utf-8"))
            self._entries = {
                key: {"id": str(value["id"]), "time": float(value["time"])}
                for key, value in data.items()
            }
        except FileNotFoundError:
            pass
        except (OSError, ValueError, TypeError, KeyError, AttributeError) as e:
            logger.error(f"No se pudo leer {self._path}, se empieza de cero: {e!r}")

    def _save(self):
        temp = self._path.with_name(f".{self._path.name}.tmp")
        try:
            temp.write_text(json.dumps(self._entries, indent=1, ensure_ascii=False), "utf-8")
            os.replace(temp, self._path)
        except OSError as e:
            logger.warning(f"No se pudo guardar {self._path}, queda solo en memoria: {e}")

    def remember(self, keys: Iterable[str], stream_id: str):
        now = time.time()
        # Solo se escribe si cambia el ID o hay que renovar la fecha
        changed = [
            key for key in keys
            if (entry := self._entries.get(key)) is None
            or entry["id"] != stream_id or now - entry["time"] >= DAY
        ]
        if not changed:
            return
        for key in changed:
            self._entries[key] = {"id": stream_id, "time": now}
        self._entries = {
            key: entry for key, entry in self._entries.items() if now - entry["time"] < self._ttl
        }
        self._save()

    def find(self, keys: Iterable[str]) -> Optional[Tuple[str, float]]:
        """El más reciente sin caducar entre esos nombres: (ID, cuándo funcionó)."""
        now = time.time()
        found = [
            entry for key in keys
            if (entry := self._entries.get(key)) and now - entry["time"] < self._ttl
        ]
        if not found:
            return None
        entry = max(found, key=lambda e: e["time"])
        return entry["id"], entry["time"]


last_working = LastWorking(LAST_WORKING_FILE, LAST_WORKING_TTL_DAYS)
