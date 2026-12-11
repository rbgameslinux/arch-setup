"""Catálogo de aplicativos para a página Adicionar/Remover.

A loja usa o catálogo AppStream quando ele está disponível (nomes, descrições,
categorias e ícones oficiais).  Em sistemas sem ``archlinux-appstream-data`` ou
sem a introspecção do AppStream, cai para os arquivos ``.desktop`` instalados e
para a busca via ``pacman``/AUR.  Nada aqui exige root.
"""

from __future__ import annotations

import hashlib
import html
import os
import re
import shutil
import subprocess
import threading
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Iterable

from distrotune.models.catalog import get_installed_pacman_packages

_HTML_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")
_ICON_LOCK = threading.Lock()
_MAX_SEARCH_RESULTS = 120

_AS = None
_POOL = None
_POOL_FAILED = False
_CATALOG: list["StoreApp"] | None = None
_OWNERS: dict[str, str] | None = None
_CATALOG_SOURCE = "desktop"


@dataclass(frozen=True)
class StoreApp:
    """Aplicativo ou pacote exibido na loja."""

    name: str
    summary: str
    pkgname: str
    app_id: str = ""
    description: str = ""
    categories: tuple[str, ...] = ()
    icon_name: str = ""
    icon_file: str = ""
    desktop_file: str = ""
    source: str = "repo"  # repo | aur | appimage
    repository: str = ""
    installed: bool = False

    @property
    def key(self) -> str:
        return f"{self.source}:{self.pkgname}"


# Grupos amigáveis para as categorias oficiais do AppStream.  A ordem importa:
# um app que pertence a mais de um grupo aparece no primeiro que combinar.
CATEGORY_GROUPS: tuple[tuple[str, frozenset[str]], ...] = (
    (
        "Jogos",
        frozenset(
            {
                "Game",
                "ActionGame",
                "AdventureGame",
                "ArcadeGame",
                "BoardGame",
                "BlocksGame",
                "CardGame",
                "Emulator",
                "Simulation",
                "SportsGame",
                "StrategyGame",
            }
        ),
    ),
    (
        "Internet",
        frozenset(
            {
                "Network",
                "WebBrowser",
                "Email",
                "Chat",
                "InstantMessaging",
                "FileTransfer",
                "P2P",
                "RemoteAccess",
                "Dialup",
                "Feed",
                "News",
                "VideoConference",
            }
        ),
    ),
    (
        "Mídia",
        frozenset(
            {
                "AudioVideo",
                "Audio",
                "Video",
                "AudioVideoEditing",
                "Player",
                "Recorder",
                "TV",
                "Music",
                "Sequencer",
                "Mixer",
                "Tuner",
            }
        ),
    ),
    (
        "Gráficos",
        frozenset(
            {
                "Graphics",
                "2DGraphics",
                "3DGraphics",
                "VectorGraphics",
                "RasterGraphics",
                "Photography",
                "Publishing",
                "Scanning",
            }
        ),
    ),
    (
        "Escritório",
        frozenset(
            {
                "Office",
                "WordProcessor",
                "Spreadsheet",
                "Presentation",
                "Calendar",
                "Calculator",
                "Finance",
                "ProjectManagement",
                "Database",
            }
        ),
    ),
    (
        "Desenvolvimento",
        frozenset(
            {
                "Development",
                "IDE",
                "Debugger",
                "WebDevelopment",
                "Programming",
                "RevisionControl",
                "GUIDesigner",
                "Profiling",
            }
        ),
    ),
    (
        "Educação & Ciência",
        frozenset(
            {
                "Education",
                "Science",
                "Math",
                "Astronomy",
                "Chemistry",
                "Physics",
                "Biology",
                "Geology",
                "Electronics",
                "MedicalSoftware",
            }
        ),
    ),
    (
        "Sistema",
        frozenset(
            {
                "System",
                "Settings",
                "Utility",
                "FileTools",
                "PackageManager",
                "Security",
                "Accessibility",
                "DesktopSettings",
                "HardwareSettings",
                "Printing",
                "Monitor",
                "PowerManagement",
                "Screensaver",
            }
        ),
    ),
)

# Apps populares mostrados primeiro.  A lista é só uma preferência: pacotes
# ausentes no catálogo são simplesmente ignorados.
FEATURED_PACKAGES: tuple[str, ...] = (
    "firefox",
    "chromium",
    "libreoffice-fresh",
    "onlyoffice-bin",
    "gimp",
    "inkscape",
    "krita",
    "blender",
    "obs-studio",
    "vlc",
    "audacity",
    "kdenlive",
    "steam",
    "lutris",
    "discord",
    "telegram-desktop",
    "signal-desktop",
    "spotify",
    "thunderbird",
    "code",
    "godot",
    "qbittorrent",
    "virt-manager",
    "gparted",
    "timeshift",
    "keepassxc",
    "bitwarden",
    "darktable",
    "shotcut",
    "handbrake",
    "filezilla",
    "remmina",
    "transmission-gtk",
    "element-desktop",
)

APPSTREAM_INSTALL_HINT = (
    "sudo pacman -S --needed appstream archlinux-appstream-data libjxl"
)


def _load_pool() -> Any | None:
    """Carrega o Pool do AppStream uma única vez, tolerando ausência."""
    global _AS, _POOL, _POOL_FAILED
    if _POOL is not None or _POOL_FAILED:
        return _POOL
    try:
        import gi

        gi.require_version("AppStream", "1.0")
        from gi.repository import AppStream

        pool = AppStream.Pool()
        pool.load()
        _AS = AppStream
        _POOL = pool
    except Exception:
        _AS = None
        _POOL = None
        _POOL_FAILED = True
    return _POOL


def appstream_available() -> bool:
    """True quando o catálogo AppStream pode ser lido nesta máquina."""
    return _load_pool() is not None


def _clean_html(value: str | None) -> str:
    if not value:
        return ""
    text = html.unescape(_HTML_TAG_RE.sub(" ", value))
    return _WS_RE.sub(" ", text).strip()


def _component_categories(component: Any) -> tuple[str, ...]:
    try:
        return tuple(str(item) for item in component.get_categories())
    except Exception:
        return ()


def _component_icon(component: Any) -> tuple[str, str]:
    """Devolve (nome do ícone no tema, arquivo de ícone em cache)."""
    icon_name = ""
    icon_file = ""
    try:
        stock = component.get_icon_stock()
        if stock is not None:
            icon_name = stock.get_name() or ""
    except Exception:
        pass
    try:
        icon = component.get_icon_by_size(128, 128)
        if icon is not None:
            kind = icon.get_kind()
            if kind in (
                _AS.IconKind.CACHED,
                _AS.IconKind.LOCAL,
            ):
                icon_file = icon.get_filename() or ""
            elif not icon_name:
                icon_name = icon.get_name() or ""
    except Exception:
        pass
    return icon_name, icon_file


def _component_desktop_id(component: Any) -> str:
    try:
        for launchable in component.get_launchables():
            for entry in launchable.get_entries():
                if entry.endswith(".desktop"):
                    return str(entry)
    except Exception:
        pass
    app_id = ""
    try:
        app_id = component.get_id() or ""
    except Exception:
        pass
    if app_id.endswith(".desktop"):
        return app_id
    return ""


def _component_to_app(component: Any, installed: bool) -> StoreApp | None:
    pkgname = ""
    try:
        pkgname = component.get_pkgname() or ""
        if not pkgname:
            pkgnames = component.get_pkgnames()
            pkgname = pkgnames[0] if pkgnames else ""
    except Exception:
        pkgname = ""
    if not pkgname:
        return None

    name = ""
    summary = ""
    description = ""
    try:
        name = component.get_name() or ""
    except Exception:
        pass
    try:
        summary = component.get_summary() or ""
    except Exception:
        pass
    try:
        description = _clean_html(component.get_description())[:2400]
    except Exception:
        description = ""

    icon_name, icon_file = _component_icon(component)
    return StoreApp(
        name=name or pkgname,
        summary=summary or "Sem descrição",
        description=description,
        pkgname=pkgname,
        app_id=_component_desktop_id(component),
        categories=_component_categories(component),
        icon_name=icon_name,
        icon_file=icon_file,
        installed=installed,
        source="repo",
    )


def _parse_desktop_entry(path: Path) -> dict[str, str]:
    """Parser mínimo do grupo ``[Desktop Entry]`` de um arquivo .desktop."""
    result: dict[str, str] = {}
    in_entry = False
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return result
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("["):
            in_entry = stripped == "[Desktop Entry]"
            continue
        if not in_entry or not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, value = stripped.split("=", 1)
        if "[" in key:  # traduções, ex.: Name[pt_BR]
            continue
        result.setdefault(key, value)
    return result


def _pacman_desktop_owners() -> dict[str, str]:
    """Mapeia /usr/share/applications/*.desktop -> pacote dono.

    Lê apenas o banco local do pacman (somente leitura), o que é rápido e não
    exige root.  Sistemas sem esse banco simplesmente recebem um mapa vazio.
    """
    global _OWNERS
    if _OWNERS is not None:
        return _OWNERS

    owners: dict[str, str] = {}
    root = Path("/var/lib/pacman/local")
    if not root.is_dir():
        _OWNERS = owners
        return owners

    try:
        for folder in root.iterdir():
            if not folder.is_dir():
                continue
            desc = folder / "desc"
            files = folder / "files"
            if not desc.is_file() or not files.is_file():
                continue
            pkgname = ""
            try:
                desc_lines = desc.read_text(
                    encoding="utf-8", errors="replace"
                ).splitlines()
            except OSError:
                continue
            for index, line in enumerate(desc_lines):
                if line.strip() == "%NAME%":
                    for candidate in desc_lines[index + 1 :]:
                        if candidate.strip():
                            pkgname = candidate.strip()
                            break
                    break
            if not pkgname:
                continue
            try:
                file_lines = files.read_text(
                    encoding="utf-8", errors="replace"
                ).splitlines()
            except OSError:
                continue
            for line in file_lines:
                if line.startswith("usr/share/applications/") and line.endswith(
                    ".desktop"
                ):
                    owners.setdefault("/" + line, pkgname)
    except OSError:
        pass
    _OWNERS = owners
    return owners


def _read_icon(value: str) -> tuple[str, str]:
    if not value:
        return "", ""
    if value.startswith("/"):
        path = Path(value)
        if path.is_file():
            return "", str(path)
        return "", ""
    return value, ""


def _desktop_to_app(
    desktop: Path, entry: dict[str, str], pkgname: str
) -> StoreApp | None:
    if entry.get("Type", "Application") != "Application":
        return None
    if entry.get("NoDisplay", "").strip().lower() == "true":
        return None
    if entry.get("Hidden", "").strip().lower() == "true":
        return None
    name = entry.get("Name", "").strip()
    if not name:
        return None
    icon_name, icon_file = _read_icon(entry.get("Icon", "").strip())
    categories = tuple(
        part.strip()
        for part in entry.get("Categories", "").split(";")
        if part.strip()
    )
    comment = entry.get("Comment", "").strip()
    return StoreApp(
        name=name,
        summary=comment or "Aplicativo instalado",
        pkgname=pkgname,
        app_id=desktop.name,
        categories=categories,
        icon_name=icon_name,
        icon_file=icon_file,
        desktop_file=str(desktop),
        installed=True,
        source="repo",
    )


def _desktop_score(app: StoreApp, desktop: Path, pkgname: str) -> tuple[int, int]:
    """Escolhe o .desktop mais representativo quando o pacote tem vários."""
    score = 0
    stem = desktop.stem.casefold()
    pkg = pkgname.casefold()
    if stem == pkg or stem == f"{pkg}.desktop":
        score += 4
    if pkg in stem:
        score += 2
    if "systemsettings" in stem or "kcm_" in stem:
        score -= 3
    if any(
        token in stem
        for token in ("service", "prompter", "viewer", "portal", "daemon")
    ):
        score -= 2
    if app.categories:
        score += 1
    return (score, -len(app.name))


def _desktop_catalog(installed: set[str]) -> list[StoreApp]:
    """Fallback: aplicativos instalados descobertos por arquivos .desktop."""
    owners = _pacman_desktop_owners()
    candidates: dict[str, tuple[StoreApp, Path]] = {}
    for folder in (
        Path("/usr/share/applications"),
        Path.home() / ".local" / "share" / "applications",
    ):
        if not folder.is_dir():
            continue
        for desktop in sorted(folder.glob("*.desktop")):
            pkgname = owners.get(str(desktop), "")
            if not pkgname or pkgname not in installed:
                continue
            entry = _parse_desktop_entry(desktop)
            app = _desktop_to_app(desktop, entry, pkgname)
            if app is None:
                continue
            current = candidates.get(pkgname)
            if current is None or _desktop_score(
                app, desktop, pkgname
            ) > _desktop_score(current[0], current[1], pkgname):
                candidates[pkgname] = (app, desktop)
    return [item[0] for item in candidates.values()]


def _dedupe_by_package(apps: Iterable[StoreApp]) -> list[StoreApp]:
    """Um cartão por pacote, preferindo o nome mais curto/representativo."""
    chosen: dict[str, StoreApp] = {}
    for app in apps:
        current = chosen.get(app.pkgname)
        if current is None:
            chosen[app.pkgname] = app
            continue
        if len(app.name) < len(current.name):
            chosen[app.pkgname] = app
    return list(chosen.values())


def load_catalog(*, force: bool = False) -> list[StoreApp]:
    """Carrega todos os apps conhecidos (instalados e disponíveis)."""
    global _CATALOG, _CATALOG_SOURCE
    if _CATALOG is not None and not force:
        return list(_CATALOG)

    installed = get_installed_pacman_packages()
    apps: list[StoreApp] = []
    source = "desktop"
    pool = _load_pool()
    if pool is not None and _AS is not None:
        try:
            for component in pool.get_components().as_array():
                if component.get_kind() != _AS.ComponentKind.DESKTOP_APP:
                    continue
                app = _component_to_app(
                    component, installed=False
                )
                if app is None:
                    continue
                if app.pkgname in installed:
                    app = replace(app, installed=True)
                apps.append(app)
            if apps:
                source = "appstream"
        except Exception:
            apps = []

    if not apps:
        apps = _desktop_catalog(installed)
    else:
        # O AppStream nem sempre cobre todos os apps instalados (Electron,
        # ferramentas do CachyOS etc.). Completa a lista com os .desktop que
        # têm pacote dono, sem duplicar o que já veio do catálogo.
        known = {app.pkgname for app in apps}
        for app in _desktop_catalog(installed):
            if app.pkgname not in known:
                apps.append(app)
                known.add(app.pkgname)

    apps = _dedupe_by_package(apps)
    apps.sort(key=lambda item: item.name.casefold())
    _CATALOG = apps
    _CATALOG_SOURCE = source
    return list(apps)


def catalog_source() -> str:
    """Indica se o catálogo em memória veio do AppStream ou dos .desktop."""
    if _CATALOG is None:
        load_catalog()
    return _CATALOG_SOURCE


def load_installed_apps(*, force: bool = False) -> list[StoreApp]:
    """Apps gráficos instalados, um por pacote."""
    installed = [app for app in load_catalog(force=force) if app.installed]
    installed.sort(key=lambda item: item.name.casefold())
    return installed


def load_available_apps(*, force: bool = False) -> list[StoreApp]:
    """Apps do catálogo que ainda não estão instalados."""
    available = [app for app in load_catalog(force=force) if not app.installed]
    available.sort(key=lambda item: item.name.casefold())
    return available


def category_label(categories: Iterable[str]) -> str:
    """Converte categorias AppStream em um grupo amigável em português."""
    values = set(categories)
    for label, names in CATEGORY_GROUPS:
        if values & names:
            return label
    return "Outros"


def category_groups(apps: Iterable[StoreApp]) -> list[tuple[str, list[StoreApp]]]:
    """Agrupa apps por categoria amigável, omitindo grupos vazios."""
    buckets: dict[str, list[StoreApp]] = {
        label: [] for label, _ in CATEGORY_GROUPS
    }
    buckets["Outros"] = []
    for app in apps:
        buckets[category_label(app.categories)].append(app)
    result: list[tuple[str, list[StoreApp]]] = []
    for label in [name for name, _ in CATEGORY_GROUPS] + ["Outros"]:
        items = sorted(buckets.get(label, []), key=lambda item: item.name.casefold())
        if items:
            result.append((label, items))
    return result


def featured_apps(
    catalog: Iterable[StoreApp] | None = None, *, limit: int = 12
) -> list[StoreApp]:
    """Destaques curados; completa com os primeiros disponíveis se faltar."""
    apps = list(catalog) if catalog is not None else load_catalog()
    available = [app for app in apps if not app.installed]
    by_pkg = {app.pkgname: app for app in available}
    picked: list[StoreApp] = []
    seen: set[str] = set()
    for pkgname in FEATURED_PACKAGES:
        app = by_pkg.get(pkgname)
        if app is not None and pkgname not in seen:
            picked.append(app)
            seen.add(pkgname)
        if len(picked) >= limit:
            return picked[:limit]
    for app in available:
        if app.pkgname in seen:
            continue
        picked.append(app)
        seen.add(app.pkgname)
        if len(picked) >= limit:
            break
    return picked[:limit]


def _matches_query(app: StoreApp, query: str) -> bool:
    term = query.casefold()
    return (
        term in app.name.casefold()
        or term in app.pkgname.casefold()
        or term in app.summary.casefold()
        or term in app.description.casefold()
    )


def _rank_results(apps: list[StoreApp], query: str) -> list[StoreApp]:
    term = query.casefold()

    def key(app: StoreApp) -> tuple[int, int, str]:
        name = app.name.casefold()
        pkg = app.pkgname.casefold()
        if pkg == term or name == term:
            rank = 0
        elif pkg.startswith(term) or name.startswith(term):
            rank = 1
        else:
            rank = 2
        return (rank, 0 if app.source == "repo" else 1, name)

    return sorted(apps, key=key)


def search_packages(
    query: str,
    *,
    include_aur: bool = False,
    logger: Any | None = None,
) -> list[StoreApp]:
    """Busca no catálogo local e, opcionalmente, nos repositórios/AUR."""
    cleaned = query.strip()
    if not cleaned or len(cleaned) > 100:
        return []

    from distrotune.backend import search as search_mod

    catalog = load_catalog()
    local = _rank_results(
        [app for app in catalog if _matches_query(app, cleaned)], cleaned
    )
    results: list[StoreApp] = []
    seen: set[str] = set()
    for app in local:
        if app.pkgname.casefold() in seen:
            continue
        seen.add(app.pkgname.casefold())
        results.append(app)

    raw_results = search_mod.search_packages(
        cleaned, include_aur=include_aur, logger=logger
    )
    installed = get_installed_pacman_packages()
    by_pkg = {app.pkgname.casefold(): app for app in catalog}
    for result in raw_results:
        key = result.name.casefold()
        if key in seen:
            continue
        seen.add(key)
        rich = by_pkg.get(key)
        if rich is not None:
            results.append(rich)
        else:
            results.append(
                StoreApp(
                    name=result.name,
                    summary=result.description or "Sem descrição",
                    pkgname=result.name,
                    source=result.source,
                    repository=result.repository,
                    installed=result.name in installed,
                )
            )
    return results[:_MAX_SEARCH_RESULTS]


# ───────────────────────────── Ícones ──────────────────────────────────────


def icon_cache_dir() -> Path:
    base = os.environ.get("XDG_CACHE_HOME")
    root = Path(base) if base else Path.home() / ".cache"
    path = root / "distrotune" / "store-icons"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _cached_icon_path(src: Path, size: int) -> Path:
    try:
        stamp = src.stat().st_mtime_ns
    except OSError:
        stamp = 0
    digest = hashlib.sha1(
        f"{src}:{stamp}:{size}".encode("utf-8", errors="replace")
    ).hexdigest()[:20]
    return icon_cache_dir() / f"{digest}.png"


def cached_icon_png(app: StoreApp, *, size: int = 128) -> Path | None:
    """Caminho de um ícone já pronto para o Gtk.Image, sem converter nada."""
    if not app.icon_file:
        return None
    src = Path(app.icon_file)
    if not src.is_file():
        return None
    if src.suffix.lower() != ".jxl":
        return src
    cached = _cached_icon_path(src, size)
    return cached if cached.is_file() else None


def _run_converter(cmd: list[str]) -> bool:
    try:
        proc = subprocess.run(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
            timeout=25,
        )
        return proc.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def _convert_to_png(src: Path, dest: Path, size: int) -> bool:
    dest.parent.mkdir(parents=True, exist_ok=True)
    djxl = shutil.which("djxl")
    if djxl and _run_converter([djxl, str(src), str(dest)]):
        return dest.is_file() and dest.stat().st_size > 0
    magick = shutil.which("magick") or shutil.which("convert")
    if magick and _run_converter(
        [magick, str(src), "-resize", f"{size}x{size}", str(dest)]
    ):
        return dest.is_file() and dest.stat().st_size > 0
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg and _run_converter(
        [ffmpeg, "-y", "-loglevel", "error", "-i", str(src), str(dest)]
    ):
        return dest.is_file() and dest.stat().st_size > 0
    try:
        from PIL import Image

        with Image.open(src) as image:
            image.convert("RGBA").resize((size, size)).save(dest)
        return dest.is_file() and dest.stat().st_size > 0
    except Exception:
        return False


def icon_png(app: StoreApp, *, size: int = 128) -> Path | None:
    """Devolve um PNG/SVG utilizável, convertendo JXL para cache se preciso."""
    cached = cached_icon_png(app, size=size)
    if cached is not None:
        return cached
    if not app.icon_file:
        return None
    src = Path(app.icon_file)
    if not src.is_file() or src.suffix.lower() != ".jxl":
        return src if src.is_file() else None
    dest = _cached_icon_path(src, size)
    with _ICON_LOCK:
        if dest.is_file():
            return dest
        if _convert_to_png(src, dest, size):
            return dest
    return None


def catalog_has_available_apps() -> bool:
    return any(not app.installed for app in load_catalog())


def reset_cache() -> None:
    """Limpa os caches em memória (usado pelos testes e pelo botão atualizar)."""
    global _CATALOG, _OWNERS, _CATALOG_SOURCE
    _CATALOG = None
    _OWNERS = None
    _CATALOG_SOURCE = "desktop"
