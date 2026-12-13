"""
Streams de procesos externos (streamlink, ffmpeg) compartidos entre clientes.

Cada stream tiene un único proceso y una tarea que lee su salida y la reparte a todos
los clientes suscritos. El proceso termina cuando se va el último cliente, tras un
margen de gracia para que volver a un canal recién dejado sea inmediato.
"""
import asyncio
import contextlib
import logging
from collections import deque
from typing import AsyncIterator, Deque, Dict, Optional, Sequence, Set

from fastapi import HTTPException
from fastapi.responses import StreamingResponse

from config import (
    STREAM_CLIENT_BUFFER_BYTES, STREAM_GRACE_SECONDS, STREAM_PRELOAD_BYTES, STREAMLINK_CHUNKSIZE
)

logger = logging.getLogger("LocalStreams.shared_stream")

# Solo se conserva el final de stderr: un stream largo no debe acumular memoria
STDERR_TAIL_BYTES = 8192
READ_TIMEOUT = 30.0
TS_PACKET = 188


def _is_mpegts(data: bytes) -> bool:
    return data[:1] == b"\x47" and (len(data) <= TS_PACKET or data[TS_PACKET] == 0x47)


class Subscription:
    """Cola de un cliente. Se itera para obtener los datos y hay que cerrarla siempre."""

    def __init__(self, stream: "SharedStream"):
        self._stream = stream
        self._chunks: Deque[bytes] = deque()
        self._wakeup = asyncio.Event()
        self._ended = False
        self.buffered = 0

    @property
    def full(self) -> bool:
        return self.buffered >= STREAM_CLIENT_BUFFER_BYTES

    def push(self, chunk: bytes):
        self._chunks.append(chunk)
        self.buffered += len(chunk)
        self._wakeup.set()

    def end(self, discard: bool = False):
        if discard:
            self._chunks.clear()
            self.buffered = 0
        self._ended = True
        self._wakeup.set()

    async def __aiter__(self) -> AsyncIterator[bytes]:
        while True:
            while self._chunks:
                chunk = self._chunks.popleft()
                self.buffered -= len(chunk)
                self._stream.client_drained()
                yield chunk
            if self._ended:
                return
            self._wakeup.clear()
            await self._wakeup.wait()

    def close(self):
        self._stream.unsubscribe(self)


class SharedStream:
    def __init__(self, hub: "StreamHub", key: tuple, name: str, cmd: Sequence[str]):
        self.key = key
        self.name = name
        self.shareable = True
        self._hub = hub
        self._cmd = cmd
        self._clients: Set[Subscription] = set()
        self._recent: Deque[bytes] = deque()  # Últimos datos, para que un cliente nuevo arranque ya
        self._recent_size = 0
        self._room = asyncio.Event()
        self._started = False
        self._grace: Optional[asyncio.TimerHandle] = None
        self._stderr = ""
        # Se resuelve con el primer chunk, o con la HTTPException del fallo de arranque
        self.ready: asyncio.Future = asyncio.get_running_loop().create_future()
        # Si nadie llega a esperarla, evita el aviso "exception was never retrieved"
        self.ready.add_done_callback(lambda f: f.cancelled() or f.exception())
        self.task = asyncio.create_task(self._run())

    # --- Clientes ---

    def subscribe(self) -> Subscription:
        if self._grace:
            self._grace.cancel()
            self._grace = None
        client = Subscription(self)
        for chunk in self._recent:
            client.push(chunk)
        self._clients.add(client)
        self._room.set()
        return client

    def unsubscribe(self, client: Subscription):
        if client not in self._clients:
            return
        self._clients.discard(client)
        self._room.set()
        if self._clients or self.task.done():
            return
        if self._started and self.shareable and STREAM_GRACE_SECONDS > 0:
            self._grace = asyncio.get_running_loop().call_later(STREAM_GRACE_SECONDS, self.stop)
        else:
            self.stop()

    def client_drained(self):
        self._room.set()

    def stop(self):
        # Retirarlo ya: quien llegue durante el cierre debe arrancar un proceso nuevo
        self._hub.forget(self)
        self.task.cancel()

    # --- Proceso ---

    async def _wait_for_room(self):
        """
        Frena la lectura mientras todos los clientes tengan el buffer lleno. El ritmo lo
        marca el más rápido: con un solo cliente equivale a la contrapresión normal.
        """
        while self._clients and all(c.full for c in self._clients):
            self._room.clear()
            await self._room.wait()

    def _broadcast(self, chunk: bytes):
        if self.shareable:
            self._recent.append(chunk)
            self._recent_size += len(chunk)
            while self._recent_size > STREAM_PRELOAD_BYTES:
                self._recent_size -= len(self._recent.popleft())
        for client in list(self._clients):
            if client.full:
                logger.warning(f"Cliente demasiado lento, desconectado de {self.name}")
                client.end(discard=True)
                self._clients.discard(client)
            else:
                client.push(chunk)

    async def _read_stderr(self, proc):
        tail = b""
        while data := await proc.stderr.read(4096):
            tail = (tail + data)[-STDERR_TAIL_BYTES:]
            self._stderr = tail.decode("utf-8", errors="ignore").strip()

    async def _run(self):
        proc = stderr_task = None
        try:
            proc = await asyncio.create_subprocess_exec(
                *self._cmd,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            logger.info(f"Proceso iniciado para {self.name} (PID {proc.pid})")
            stderr_task = asyncio.create_task(self._read_stderr(proc))
            await self._pump(proc, stderr_task)
        except asyncio.CancelledError:
            logger.info(f"Stream sin clientes, cerrando {self.name}")
            raise
        except Exception as e:
            logger.error(f"Error en {self.name}: {e!r}")
            self._fail(500, f"Error en {self.name}")
        finally:
            self._hub.forget(self)
            if self._grace:
                self._grace.cancel()
            self._fail(503, "Stream cerrado")
            for client in self._clients:
                client.end()
            if proc:
                await self._terminate(proc)
            if stderr_task:
                stderr_task.cancel()
            if self._stderr:
                level = logging.DEBUG if self._started else logging.WARNING
                logger.log(level, f"stderr de {self.name}: {self._stderr}")

    def _fail(self, status: int, detail: str):
        if not self.ready.done():
            self.ready.set_exception(HTTPException(status, detail))

    async def _pump(self, proc, stderr_task):
        pending = b""
        while True:
            await self._wait_for_room()
            try:
                data = await asyncio.wait_for(proc.stdout.read(STREAMLINK_CHUNKSIZE), READ_TIMEOUT)
            except asyncio.TimeoutError:
                logger.error(f"Timeout leyendo de {self.name}")
                self._fail(504, "Timeout esperando el stream")
                return

            if not data:
                if not self._started:
                    with contextlib.suppress(asyncio.TimeoutError):
                        await asyncio.wait_for(asyncio.shield(stderr_task), 5.0)
                    logger.error(f"{self.name} terminó sin emitir datos: {self._stderr}")
                    self._fail(500, f"{self.name} falló: {self._stderr}")
                elif pending:
                    self._broadcast(pending)
                logger.info(f"Stream terminado: {self.name}")
                return

            if not self._started:
                # Solo se puede entrar a mitad de un MPEG-TS; en MP4 o MKV la cabecera va al
                # principio. Los que ya esperaban sí lo reciben entero.
                self.shareable = _is_mpegts(data)
                if not self.shareable:
                    logger.info(f"{self.name} no emite MPEG-TS: no se comparte entre clientes")
                    self._hub.forget(self)

            if self.shareable:
                # Repartir paquetes enteros, para que todo cliente empiece en un límite de paquete
                data = pending + data
                cut = len(data) - len(data) % TS_PACKET
                data, pending = data[:cut], data[cut:]
                if not data:
                    continue

            self._broadcast(data)
            if not self._started:
                self._started = True
                if not self.ready.done():
                    self.ready.set_result(None)

    async def _terminate(self, proc):
        if proc.returncode is not None:
            return
        with contextlib.suppress(ProcessLookupError):
            proc.terminate()
            try:
                await asyncio.wait_for(proc.wait(), 5.0)
            except asyncio.TimeoutError:
                logger.warning(f"Forzando terminación de {self.name}")
                proc.kill()
                await proc.wait()


class StreamHub:
    def __init__(self):
        self._shared: Dict[tuple, SharedStream] = {}
        self._tasks: Set[asyncio.Task] = set()  # Incluye los no compartibles y los que se están cerrando

    def forget(self, stream: SharedStream):
        if self._shared.get(stream.key) is stream:
            del self._shared[stream.key]

    async def open(self, key: tuple, name: str, cmd: Sequence[str]) -> Subscription:
        """
        Suscribe a un cliente al stream `key`, arrancando el proceso si hace falta. Vuelve
        cuando hay datos; si el arranque falla lanza HTTPException.
        """
        stream = self._shared.get(key)
        if stream is None:
            stream = self._shared[key] = SharedStream(self, key, name, cmd)
            self._tasks.add(stream.task)
            stream.task.add_done_callback(self._tasks.discard)
        else:
            logger.info(f"Reutilizando el proceso de {name}")

        client = stream.subscribe()
        try:
            # shield: que un cliente se rinda no debe afectar a los demás
            await asyncio.shield(stream.ready)
        except BaseException:
            client.close()
            raise
        return client

    async def close_all(self):
        tasks = list(self._tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


hub = StreamHub()


class SubscriptionResponse(StreamingResponse):
    """
    Cierra la suscripción al acabar la respuesta pase lo que pase. No basta un `finally`
    en el generador: si el cliente se va antes de empezar, el generador no se ejecuta.
    """

    def __init__(self, client: Subscription, media_type: str):
        super().__init__(
            client.__aiter__(),
            media_type=media_type,
            headers={"Cache-Control": "no-store", "Accept-Ranges": "none"},
        )
        self._client = client

    def release(self):
        """Para una respuesta que no se va a enviar."""
        self._client.close()

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            self.release()
