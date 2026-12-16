import asyncio
import logging
import re
from typing import Optional

from aiohttp import ClientError, ClientResponse, ClientSession, ClientTimeout
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse

from config import ACESTREAM_PROXY_HOST, ACESTREAM_PROXY_PORT
from utils import cancel_on_disconnect, parse_quality

router = APIRouter()
logger = logging.getLogger("LocalStreams.acestream")

# Un canal P2P puede tardar en encontrar peers
FIRST_CHUNK_TIMEOUT = 60.0

# Variable global para la sesión HTTP (será inyectada desde main)
http_session: ClientSession = None

def set_http_session(session: ClientSession):
    global http_session
    http_session = session


class ProxyResponse(StreamingResponse):
    """Cierra la conexión con acestream al acabar, aunque el cliente se vaya antes de empezar."""

    def __init__(self, upstream: ClientResponse, content):
        super().__init__(content, media_type='video/mp4', headers={"Cache-Control": "no-cache"})
        self._upstream = upstream

    def release(self):
        """Para una respuesta que no se va a enviar."""
        self._upstream.close()

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            self.release()


async def open_acestream(stream_id: Optional[str], quality: Optional[str] = None) -> ProxyResponse:
    """
    Abre el stream y vuelve cuando ya hay datos: con el 200 enviado ya no se podría
    informar de un fallo.
    """
    if not stream_id or not re.fullmatch(r"[a-fA-F0-9]{40}", stream_id):
        raise HTTPException(400, "ID de stream inválido")

    params = {"id": stream_id}
    height = re.match(r"\d+", parse_quality(quality))
    if height:
        params["quality"] = height.group()

    upstream = None
    try:
        async with asyncio.timeout(FIRST_CHUNK_TIMEOUT):
            upstream = await http_session.get(
                f"http://{ACESTREAM_PROXY_HOST}:{ACESTREAM_PROXY_PORT}/ace/getstream",
                params=params,
                timeout=ClientTimeout(total=None, connect=30)
            )
            if upstream.status != 200:
                raise HTTPException(504, f"Acestream devolvió: {upstream.status}")
            first_chunk = await upstream.content.readany()
            if not first_chunk:
                raise HTTPException(504, "Acestream no envió datos")
    except BaseException as e:
        if upstream:
            upstream.close()
        if isinstance(e, (ClientError, TimeoutError)):
            logger.error(f"Error conectando con acestream {stream_id}: {e!r}")
            raise HTTPException(504, "Error de conexión con acestream") from e
        raise

    logger.info(f"Proxy transparente activo para {stream_id}")

    async def proxy():
        yield first_chunk
        try:
            async for chunk in upstream.content.iter_any():
                yield chunk
        except (ClientError, TimeoutError) as e:
            logger.error(f"Stream {stream_id} cortado: {e!r}")

    return ProxyResponse(upstream, proxy())


@router.get("/acestream/video")
async def ace_stream(request: Request):
    params = request.query_params
    return await cancel_on_disconnect(request, open_acestream(params.get('id'), params.get('quality')))
