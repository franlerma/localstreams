import asyncio
import os
import socket
import sys
import tempfile
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT / "app"))


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


ACE_PORT = free_port()
M3U_DIR = tempfile.TemporaryDirectory()
os.environ.update({
    "APP_M3U_DIR": M3U_DIR.name,
    "STREAMLINK_BINARY": str(ROOT / "tests" / "fake_streamlink.py"),
    "ACESTREAM_PROXY_HOST": "127.0.0.1",
    "ACESTREAM_PROXY_PORT": str(ACE_PORT),
    "STREAM_GRACE_SECONDS": "0.5",
    "STREAM_CLIENT_BUFFER_BYTES": "400000",
    "PLAY_SOURCE_TIMEOUT": "1",
    "PLAY_SOURCE_MAX_TIMEOUT": "2.5",
    "PLAY_SLOW_SOURCE_TIMEOUT": "1",
    "PLAY_STAGGER": "0.3",
    "PLAY_PROBE_SECONDS": "0.5",
    "COLLECT_CACHE_TTL": "0",
    "BLACKLIST_REFRESH_SECONDS": "0",
    "LAST_WORKING_FILE": str(Path(M3U_DIR.name) / "last_working.json"),
    "LAST_WORKING_AFTER_SECONDS": "0.5",
})

ACE_OK, ACE_ERROR, ACE_EMPTY, ACE_HANG = "a" * 40, "b" * 40, "c" * 40, "d" * 40
# Tardan 0,4 s en arrancar; la segunda da muy poco vídeo y se queda parada
ACE_HD, ACE_HD_STALLED = "e" * 40, "f" * 40

ACE_LIVE = "1" * 40  # Da datos sin parar

# Conexiones de ACE_HANG, ACE_HD y ACE_HD_STALLED que siguen abiertas
open_hangs = set()

# Listas M3U que sirve el CDN falso: {nombre: texto}
playlists = {}


def ts_video(seconds: float, start: float = 1000) -> bytes:
    """MPEG-TS que solo lleva el reloj, cada 0,1 s."""
    packets = []
    for i in range(round(seconds * 10) + 1):
        pcr = round((start + i / 10) * 90_000) << 7
        header = bytes([0x47, 0x01, 0x00, 0x20, 183, 0x10]) + pcr.to_bytes(5, "big") + b"\0"
        packets.append(header.ljust(188, b"\xff"))
    return b"".join(packets)


async def _fake_upstream():
    """Hace de acexy y de CDN."""
    from aiohttp import web

    async def getstream(request):
        stream_id = request.query["id"]
        if stream_id == ACE_ERROR:
            return web.Response(status=500)
        response = web.StreamResponse()
        await response.prepare(request)
        if stream_id in (ACE_HANG, ACE_HD, ACE_HD_STALLED):
            open_hangs.add(id(request))
            try:
                if stream_id != ACE_HANG:
                    await asyncio.sleep(0.4)
                    await response.write(ts_video(20 if stream_id == ACE_HD else 0.2))
                while request.transport and not request.transport.is_closing():
                    await asyncio.sleep(0.05)
            except ConnectionError:
                pass  # El cliente se ha ido antes de escribir
            finally:
                open_hangs.discard(id(request))
        if stream_id == ACE_LIVE:
            try:
                while request.transport and not request.transport.is_closing():
                    await response.write(b"live")
                    await asyncio.sleep(0.05)
            except ConnectionError:
                pass
        if stream_id == ACE_OK:
            await response.write(b"ace quality=" + request.query.get("quality", "none").encode())
        return response

    app = web.Application()
    app.router.add_get("/ace/getstream", getstream)
    app.router.add_get("/ace/status", lambda r: web.Response())
    app.router.add_get("/live.m3u8", lambda r: web.Response(text="#EXTM3U"))

    async def playlist(request):
        text = playlists.get(request.match_info["name"])
        return web.Response(text=text) if text else web.Response(status=404)

    app.router.add_get("/lists/{name}", playlist)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", ACE_PORT).start()


@pytest.fixture(scope="session")
def m3u_dir():
    return Path(M3U_DIR.name)


@pytest.fixture(scope="session")
def cdn():
    return f"http://127.0.0.1:{ACE_PORT}"


@pytest.fixture(scope="session")
def server(tmp_path_factory):
    """La app en un uvicorn real: las desconexiones de clientes no se reproducen con TestClient."""
    import uvicorn

    os.environ["FAKE_STREAMLINK_LOG"] = str(tmp_path_factory.mktemp("log") / "starts")
    import localstream

    # En un hilo no se pueden instalar señales, y el apagado real mata el proceso
    async def no_exit():
        from utils.shared_stream import hub
        await hub.close_all()

    localstream.shutdown = no_exit
    port = free_port()
    uv = uvicorn.Server(uvicorn.Config(localstream.app, host="127.0.0.1", port=port, log_config=None))

    async def main():
        asyncio.get_running_loop().add_signal_handler = lambda *a: None
        await _fake_upstream()
        await uv.serve()

    thread = threading.Thread(target=lambda: asyncio.run(main()), daemon=True)
    thread.start()
    while not uv.started:
        assert thread.is_alive()
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}"
    uv.should_exit = True
    thread.join(15)


@pytest.fixture
def starts(server):
    """Arranques de streamlink de una URL: lista de (pid, calidad)."""
    def read(url):
        log = Path(os.environ["FAKE_STREAMLINK_LOG"])
        lines = [line.split() for line in log.read_text().splitlines()] if log.exists() else []
        return [(int(pid), quality) for pid, u, quality in lines if u == url]
    return read


@pytest.fixture(autouse=True)
def clean_state(server):
    from handlers import play
    (Path(M3U_DIR.name) / "play_blacklist.txt").unlink(missing_ok=True)
    play.history.clear()
    play._probing = None
    play.last_working._entries.clear()
    (Path(M3U_DIR.name) / "last_working.json").unlink(missing_ok=True)
