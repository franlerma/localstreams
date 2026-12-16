import asyncio
import logging
from typing import Awaitable, TypeVar

from fastapi import HTTPException, Request

logger = logging.getLogger("LocalStreams.disconnect")

T = TypeVar("T")


async def _wait_disconnect(request: Request):
    while (await request.receive())["type"] != "http.disconnect":
        pass


async def cancel_on_disconnect(request: Request, work: Awaitable[T]) -> T:
    """
    Espera a `work`, cancelándolo si el cliente se va antes. Starlette solo detecta la
    desconexión cuando ya hay respuesta, y abrir un stream puede tardar hasta un minuto.
    """
    task = asyncio.ensure_future(work)
    watcher = asyncio.create_task(_wait_disconnect(request))
    try:
        await asyncio.wait({task, watcher}, return_when=asyncio.FIRST_COMPLETED)
        if task.done():
            return task.result()
        logger.info(f"Cliente desconectado durante la espera: {request.url.path}")
        raise HTTPException(499, "Cliente desconectado")
    finally:
        # Esperar a que terminen: así la fuente queda cerrada al salir de aquí
        pending = [t for t in (task, watcher) if not t.done()]
        for t in pending:
            t.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
