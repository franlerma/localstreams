import logging
import shutil
from typing import Optional

from fastapi import APIRouter, HTTPException, Request

from config import STREAMLINK_BINARY, STREAMLINK_MUX_FORMAT
from utils import cancel_on_disconnect, parse_quality
from utils.shared_stream import SubscriptionResponse, hub

router = APIRouter()
logger = logging.getLogger("LocalStreams.streamlink")


async def open_streamlink(url: Optional[str], quality: Optional[str] = None) -> SubscriptionResponse:
    """Abre (o reutiliza) el stream y vuelve cuando ya hay datos."""
    if not url or not url.startswith(('http://', 'https://')):
        raise HTTPException(400, "URL inválida")
    quality = parse_quality(quality)

    streamlink_path = shutil.which(STREAMLINK_BINARY)
    if not streamlink_path:
        logger.error(f"Streamlink no encontrado en PATH: {STREAMLINK_BINARY}")
        raise HTTPException(500, "Streamlink no está disponible")

    cmd = [
        streamlink_path,
        url,
        # Si la calidad pedida no existe en el canal, usar la mejor
        quality if quality == 'best' else f'{quality},best',
        '--stdout',
        '--retry-streams', '3',
        '--retry-max', '5',
        '--http-timeout', '60',
        # Los canales DASH salen en Matroska por defecto, y solo MPEG-TS se puede compartir
        '--ffmpeg-fout', STREAMLINK_MUX_FORMAT
    ]
    client = await hub.open(('streamlink', url, quality), f"streamlink {url} ({quality})", cmd)
    return SubscriptionResponse(client, media_type='video/mp4')


@router.get("/streamlink/video")
async def stream_video(request: Request):
    """Stream de streamlink, compartido entre los clientes que ven el mismo canal"""
    params = request.query_params
    return await cancel_on_disconnect(request, open_streamlink(params.get('url'), params.get('quality')))
