import os
import logging

def get_env(key: str, default: str, type_cast: type = str):
    """Obtiene variable de entorno con validación de tipo"""
    value = os.getenv(key, default)
    try:
        return type_cast(value)
    except ValueError:
        logging.error(f"Valor inválido para {key}: {value}. Usando default.")
        return type_cast(default)

# Configuración de Acestream
ACEXY_LISTEN_ADDR = get_env("ACEXY_LISTEN_ADDR", ":8080", str)
ACESTREAM_PROXY_HOST = get_env("ACESTREAM_PROXY_HOST", "127.0.0.1", str)
ACESTREAM_PROXY_PORT = get_env("ACESTREAM_PROXY_PORT", ACEXY_LISTEN_ADDR.split(":")[1], int)

# Configuración de Streamlink
STREAMLINK_CHUNKSIZE = get_env("STREAMLINK_CHUNKSIZE", "131072", int)
STREAMLINK_BINARY = get_env("STREAMLINK_BINARY", "streamlink", str)
# Con "matroska" se admiten más códecs (VP9, AV1), pero esos canales no se comparten
STREAMLINK_MUX_FORMAT = get_env("STREAMLINK_MUX_FORMAT", "mpegts", str)

# Configuración general de la app
APP_PORT = get_env("ACESTREAM_APP_PORT", "15123", int)
M3U_DIR = get_env("APP_M3U_DIR", "/data/m3u", str)
LOG_LEVEL = get_env("APP_LOG_LEVEL", "INFO", str)
MAX_CONNECTIONS = get_env("APP_MAX_CONNECTIONS", "100", int)

# Streams compartidos: margen antes de cerrar un proceso sin clientes, datos en cola por
# cliente antes de considerarlo lento, y datos recientes que recibe un cliente nuevo
STREAM_GRACE_SECONDS = get_env("STREAM_GRACE_SECONDS", "10", float)
STREAM_CLIENT_BUFFER_BYTES = get_env("STREAM_CLIENT_BUFFER_BYTES", str(16 * 1024 * 1024), int)
# Como mucho medio buffer: si lo llenara, el cliente nuevo contaría como lento nada más entrar
STREAM_PRELOAD_BYTES = min(
    get_env("STREAM_PRELOAD_BYTES", str(2 * 1024 * 1024), int),
    STREAM_CLIENT_BUFFER_BYTES // 2
)

# /play: segundos máximos por fuente (la lenta aplica a Brightcove y GlobalMEST, que abren un navegador)
PLAY_SOURCE_TIMEOUT = get_env("PLAY_SOURCE_TIMEOUT", "8", float)
# Si no queda otra fuente esperando sitio, cortar no ahorra nada: se espera hasta este límite
PLAY_SOURCE_MAX_TIMEOUT = max(PLAY_SOURCE_TIMEOUT, get_env("PLAY_SOURCE_MAX_TIMEOUT", "15", float))
PLAY_SLOW_SOURCE_TIMEOUT = get_env("PLAY_SLOW_SOURCE_TIMEOUT", "20", float)
# Si una fuente no da vídeo en estos segundos se lanza la siguiente sin cancelarla, con un
# máximo de fuentes abriéndose a la vez
PLAY_STAGGER = get_env("PLAY_STAGGER", "2", float)
PLAY_MAX_PARALLEL = max(1, get_env("PLAY_MAX_PARALLEL", "3", int))
# Segundos durante los que una fuente que ha fallado se deja para el final (más si falla varias
# veces seguidas), y durante los que se empieza por la que ha funcionado
PLAY_FAILURE_TTL = get_env("PLAY_FAILURE_TTL", "120", float)
PLAY_SUCCESS_TTL = get_env("PLAY_SUCCESS_TTL", "600", float)

# Si gana una fuente de menos resolución, segundos durante los que se prueba de fondo una mejor
# para usarla la próxima vez (0 = no probar)
PLAY_PROBE_SECONDS = get_env("PLAY_PROBE_SECONDS", "10", float)

# collect: segundos que se guarda una lista M3U externa
COLLECT_CACHE_TTL = get_env("COLLECT_CACHE_TTL", "300", float)

# IDs de AceStream que /play no usa nunca, y cada cuántos segundos se mira si el archivo ha cambiado
BLACKLIST_FILE = get_env("BLACKLIST_FILE", os.path.join(M3U_DIR, "play_blacklist.txt"), str)
BLACKLIST_REFRESH_SECONDS = get_env("BLACKLIST_REFRESH_SECONDS", "30", float)

# Último ID que funcionó para cada canal, que /play usa si el canal desaparece de las listas.
# Se guarda cuando lleva viéndose sin cortes LAST_WORKING_AFTER_SECONDS y caduca a los
# LAST_WORKING_TTL_DAYS días (0 = no usarlo)
LAST_WORKING_FILE = get_env("LAST_WORKING_FILE", "/data/state/last_working.json", str)
LAST_WORKING_AFTER_SECONDS = get_env("LAST_WORKING_AFTER_SECONDS", "60", float)
LAST_WORKING_TTL_DAYS = get_env("LAST_WORKING_TTL_DAYS", "7", float)
