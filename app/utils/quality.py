import re
from typing import Optional

from fastapi import HTTPException

# Debe empezar por alfanumérico: el valor acaba en la línea de comandos de streamlink
# y algo como "--player=..." se interpretaría como una opción.
_QUALITY_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_+]*")


def parse_quality(value: Optional[str]) -> str:
    """Valida la calidad pedida. Vacía o ausente equivale a 'best'."""
    if not value:
        return "best"
    if not _QUALITY_RE.fullmatch(value):
        raise HTTPException(400, "Calidad inválida")
    return f"{value}p" if value.isdigit() else value
