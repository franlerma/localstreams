"""Lectura del reloj (PCR) de un MPEG-TS."""
from typing import Optional

PACKET = 188
SYNC = 0x47
# La norma pide un PCR cada 0,1 s; un salto mayor es un corte, no vídeo recibido
MAX_GAP_SECONDS = 1.0


class VideoClock:
    """Cuenta los segundos de vídeo que contiene un MPEG-TS, sea cual sea su bitrate."""

    def __init__(self):
        self.seconds = 0.0
        self._pid: Optional[int] = None
        self._last = 0.0
        self._rest = b""

    def feed(self, data: bytes):
        data = self._rest + data
        pos = 0
        while pos + PACKET <= len(data):
            if data[pos] != SYNC:
                pos = data.find(SYNC, pos + 1)
                if pos < 0:
                    pos = len(data)
                continue
            # Con campo de adaptación, que sea lo bastante largo y que lleve PCR
            if data[pos + 3] & 0x20 and data[pos + 4] >= 7 and data[pos + 5] & 0x10:
                pid = (data[pos + 1] & 0x1F) << 8 | data[pos + 2]
                base = int.from_bytes(data[pos + 6:pos + 11], "big") >> 7
                self._tick(pid, base / 90_000)
            pos += PACKET
        self._rest = data[pos:]

    def _tick(self, pid: int, now: float):
        if self._pid is None:
            self._pid = pid
        elif pid != self._pid:
            return
        elif 0 < now - self._last < MAX_GAP_SECONDS:
            self.seconds += now - self._last
        self._last = now
