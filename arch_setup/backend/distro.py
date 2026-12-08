"""Detecção da distribuição para adaptar ajustes que já existem no sistema."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

OS_RELEASE_PATH = Path("/etc/os-release")


@dataclass(frozen=True)
class DistroInfo:
    """Dados mínimos lidos de ``/etc/os-release``."""

    id: str
    id_like: tuple[str, ...]
    name: str

    @property
    def ids(self) -> tuple[str, ...]:
        """Retorna o ``ID`` seguido pelos identificadores de ``ID_LIKE``."""
        return (self.id, *self.id_like)


def parse_os_release(text: str) -> dict[str, str]:
    """Converte o conteúdo de ``os-release`` em um dicionário."""
    data: dict[str, str] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if key:
            data[key] = value
    return data


def detect_distro(os_release: Path = OS_RELEASE_PATH) -> DistroInfo:
    """Lê ``/etc/os-release`` e devolve ID, ID_LIKE e nome da distro."""
    try:
        text = os_release.read_text(encoding="utf-8")
    except OSError:
        text = ""
    data = parse_os_release(text)
    distro_id = data.get("ID", "").strip().lower()
    id_like = tuple(
        item.strip().lower()
        for item in data.get("ID_LIKE", "").split()
        if item.strip()
    )
    name = data.get("PRETTY_NAME") or data.get("NAME") or distro_id or "Linux"
    return DistroInfo(id=distro_id, id_like=id_like, name=name)


def is_cachyos(os_release: Path = OS_RELEASE_PATH) -> bool:
    """``True`` quando a distro é CachyOS (ou se declara derivada dela)."""
    return "cachyos" in detect_distro(os_release).ids
