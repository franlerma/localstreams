import logging
import shutil
from typing import Optional

from fastapi import APIRouter, HTTPException, Request

from utils import cancel_on_disconnect
from utils.shared_stream import SubscriptionResponse, hub

router = APIRouter()
logger = logging.getLogger("LocalStreams.hls_mux")


async def open_hls_mux(video_url: Optional[str], audio_url: Optional[str]) -> SubscriptionResponse:
    """Abre (o reutiliza) el mux y vuelve cuando ya hay datos."""
    if not video_url or not audio_url:
        raise HTTPException(400, "Se requieren los parámetros 'video' y 'audio'")

    if not (video_url.startswith(('http://', 'https://')) and audio_url.startswith(('http://', 'https://'))):
        raise HTTPException(400, "URLs inválidas")

    ffmpeg_path = shutil.which('ffmpeg')
    if not ffmpeg_path:
        logger.error("FFmpeg no encontrado en PATH")
        raise HTTPException(500, "FFmpeg no está disponible")

    cmd = [
        ffmpeg_path,
        '-hide_banner',
        '-loglevel', 'warning',  # Solo avisos y errores
        '-nostats',  # Sin línea de progreso en stderr
        '-i', video_url,
        '-i', audio_url,
        '-c', 'copy',  # Copy sin recodificar
        '-f', 'mpegts',  # Formato MPEG-TS para mejor compatibilidad con streaming
        '-'  # Output a stdout
    ]
    client = await hub.open(('hls', video_url, audio_url), f"ffmpeg {video_url[:100]}", cmd)
    return SubscriptionResponse(client, media_type='video/mp2t')


@router.get("/hls/mux")
async def mux_hls_streams(request: Request):
    """
    Combina dos streams HLS separados (video + audio) en uno solo usando FFmpeg.
    Parámetros:
    - video: URL del stream M3U8 de video
    - audio: URL del stream M3U8 de audio
    """
    params = request.query_params
    return await cancel_on_disconnect(request, open_hls_mux(params.get('video'), params.get('audio')))
