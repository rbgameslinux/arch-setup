"""Página Adicionar/Remover — loja de apps, pacotes e AppImages.

A página tem três subitens:

* **Adicionar** — destaques, categorias e busca no catálogo AppStream; a busca
  também consulta os repositórios oficiais e, se o usuário ativar, o AUR.
* **Remover** — aplicativos gráficos instalados, em grade, com desinstalação
  via ``pacman -Rns``.
* **AppImages** — instalação de AppImages do catálogo e de arquivos avulsos,
  integração estilo Gear Lever e remoção dos AppImages já integrados.
"""

from __future__ import annotations

import threading
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from typing import Callable

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gdk, Gio, GLib, Gtk, Pango

from arch_setup.backend import appimages as appimages_mod
from arch_setup.backend import aur as aur_mod
from arch_setup.backend import gearlever as gearlever_mod
from arch_setup.backend import store as store_mod
from arch_setup.backend.runner import (
    ExecutionPlan,
    PrivilegedBatch,
    PrivilegedTask,
    TaskLogger,
    UserStep,
)
from arch_setup.models.catalog import (
    OPTIONAL_PACKAGES,
    PackageItem,
    detect_aur_helper,
)
from arch_setup.ui.execution_dialog import ExecutionDialog

APPIMAGE_ICONS = {
    "heroic-games-launcher": "applications-games",
    "protonup-qt": "applications-games",
    "nexus-launcher": "applications-games",
    "recomp-launcher": "applications-games",
    "epic-games-launcher": "applications-games",
    "zapzap": "internet-chat",
}

APPIMAGE_NAMES = {
    "heroic-games-launcher": "Heroic Games Launcher",
    "protonup-qt": "ProtonUp-Qt",
    "nexus-launcher": "Nexus Launcher",
    "recomp-launcher": "RecompLauncher",
    "epic-games-launcher": "Epic Games Launcher",
    "zapzap": "ZapZap",
}

_CARD_COLUMNS = 4
_CATEGORY_PAGE = 24
_SEARCH_LIMIT = 60


class AddRemovePage(Gtk.Box):
    """Loja local com Adicionar, Remover e AppImages."""

    def __init__(self) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self._catalog: list[store_mod.StoreApp] = []
        self._available: list[store_mod.StoreApp] = []
        self._installed_apps: list[store_mod.StoreApp] = []
        self._appimage_entries: list[appimages_mod.InstalledAppImage] = []

        self._category = "Todos"
        self._category_map: dict[str, list[store_mod.StoreApp]] = {}
        self._category_apps: list[store_mod.StoreApp] = []
        self._category_limit = _CATEGORY_PAGE
        self._building_categories = False

        self._aur_enabled = False
        self._search_generation = 0
        self._search_timeout_id = 0
        self._searching = False

        self._gearlever_detected = gearlever_mod.is_available()
        self._gearlever_user_changed = False
        self._gearlever_updating = False

        self._executor = ThreadPoolExecutor(
            max_workers=4, thread_name_prefix="store-icons"
        )
        self.connect("destroy", self._on_destroy)

        self._build_ui()
        GLib.idle_add(self._refresh_state)

    # ─────────────────────────── Construção da UI ───────────────────────────

    def _build_ui(self) -> None:
        self._install_css()
        switcher = Adw.ViewSwitcher()
        switcher.set_policy(Adw.ViewSwitcherPolicy.WIDE)
        switcher.set_margin_top(8)
        switcher.set_margin_bottom(4)
        switcher.set_halign(Gtk.Align.CENTER)

        self._view_stack = Adw.ViewStack()
        self._view_stack.set_vexpand(True)
        self._view_stack.add_titled_with_icon(
            self._build_add_page(),
            "add",
            "Adicionar",
            "list-add-symbolic",
        )
        self._view_stack.add_titled_with_icon(
            self._build_remove_page(),
            "remove",
            "Remover",
            "user-trash-symbolic",
        )
        self._view_stack.add_titled_with_icon(
            self._build_appimages_page(),
            "appimages",
            "AppImages",
            "application-x-executable-symbolic",
        )
        switcher.set_stack(self._view_stack)

        self.append(switcher)
        self.append(self._view_stack)

    def _install_css(self) -> None:
        display = Gdk.Display.get_default()
        if display is None:
            return
        provider = Gtk.CssProvider()
        provider.load_from_data(
            ".store-chips button {"
            "  padding: 2px 8px;"
            "  min-height: 0;"
            "  font-size: 11px;"
            "}"
        )
        Gtk.StyleContext.add_provider_for_display(
            display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )

    def _scrolled(self, box: Gtk.Box) -> Gtk.ScrolledWindow:
        clamp = Adw.Clamp()
        clamp.set_maximum_size(1100)
        clamp.set_tightening_threshold(820)
        clamp.set_child(box)
        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.set_child(clamp)
        scroll.set_vexpand(True)
        return scroll

    def _content_box(self) -> Gtk.Box:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        box.set_margin_top(14)
        box.set_margin_bottom(26)
        box.set_margin_start(18)
        box.set_margin_end(18)
        return box

    def _new_card_grid(self) -> Gtk.Grid:
        grid = Gtk.Grid()
        grid.set_column_homogeneous(True)
        grid.set_column_spacing(10)
        grid.set_row_spacing(10)
        grid.set_valign(Gtk.Align.START)
        return grid

    @staticmethod
    def _clear_grid(grid: Gtk.Grid) -> None:
        child = grid.get_first_child()
        while child is not None:
            next_child = child.get_next_sibling()
            grid.remove(child)
            child = next_child

    @staticmethod
    def _append_card(grid: Gtk.Grid, card: Gtk.Widget) -> None:
        index = 0
        child = grid.get_first_child()
        while child is not None:
            index += 1
            child = child.get_next_sibling()
        grid.attach(card, index % _CARD_COLUMNS, index // _CARD_COLUMNS, 1, 1)

    def _new_chips_flowbox(self) -> Gtk.FlowBox:
        flow = Gtk.FlowBox()
        flow.set_selection_mode(Gtk.SelectionMode.NONE)
        flow.set_homogeneous(False)
        flow.set_column_spacing(6)
        flow.set_row_spacing(6)
        flow.set_max_children_per_line(30)
        flow.set_min_children_per_line(1)
        flow.set_valign(Gtk.Align.START)
        return flow

    def _section_title(self, title: str, subtitle: str = "") -> Gtk.Box:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        label = Gtk.Label(label=title)
        label.set_xalign(0.0)
        label.add_css_class("title-2")
        box.append(label)
        if subtitle:
            sub = Gtk.Label(label=subtitle)
            sub.set_xalign(0.0)
            sub.set_wrap(True)
            sub.add_css_class("dim-label")
            sub.add_css_class("caption")
            box.append(sub)
        return box

    # ───────────────────────────── Aba Adicionar ────────────────────────────

    def _build_add_page(self) -> Gtk.Widget:
        box = self._content_box()

        self._category_chips = self._new_chips_flowbox()
        self._category_chips.add_css_class("store-chips")
        box.append(self._category_chips)

        top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        self._add_search_entry = Gtk.SearchEntry()
        self._add_search_entry.set_placeholder_text(
            "Buscar aplicativos e pacotes (ex.: gimp, obs, vlc)"
        )
        self._add_search_entry.set_hexpand(True)
        self._add_search_entry.connect("search-changed", self._on_search_changed)
        top.append(self._add_search_entry)

        self._add_spinner = Gtk.Spinner()
        self._add_spinner.set_visible(False)
        top.append(self._add_spinner)

        aur_label = Gtk.Label(label="AUR")
        aur_label.add_css_class("caption")
        aur_label.add_css_class("dim-label")
        top.append(aur_label)
        self._aur_switch = Gtk.Switch()
        self._aur_switch.set_valign(Gtk.Align.CENTER)
        self._aur_switch.set_tooltip_text(
            "Incluir resultados do Arch User Repository na busca"
        )
        self._aur_switch.connect("notify::active", self._on_aur_toggled)
        top.append(self._aur_switch)

        self._aur_hint = Gtk.Label(label="")
        self._aur_hint.set_xalign(0.0)
        self._aur_hint.add_css_class("dim-label")
        self._aur_hint.add_css_class("caption")

        box.append(top)
        box.append(self._aur_hint)

        self._catalog_banner = Adw.Banner()
        self._catalog_banner.set_button_label("Detalhes")
        self._catalog_banner.connect("button-clicked", self._on_banner_clicked)
        box.append(self._catalog_banner)

        self._browse_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        self._browse_box.append(
            self._section_title(
                "Destaques",
                "Aplicativos populares disponíveis para instalar.",
            )
        )
        self._featured_grid = self._new_card_grid()
        self._browse_box.append(self._featured_grid)

        self._category_title_box = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL, spacing=8
        )
        self._category_title = Gtk.Label(label="Explorar")
        self._category_title.set_xalign(0.0)
        self._category_title.add_css_class("title-2")
        self._category_title.set_hexpand(True)
        self._category_count = Gtk.Label(label="")
        self._category_count.add_css_class("dim-label")
        self._category_count.add_css_class("caption")
        self._category_title_box.append(self._category_title)
        self._category_title_box.append(self._category_count)
        self._browse_box.append(self._category_title_box)

        self._category_grid = self._new_card_grid()
        self._browse_box.append(self._category_grid)

        self._more_button = Gtk.Button(label="Mostrar mais")
        self._more_button.set_halign(Gtk.Align.CENTER)
        self._more_button.connect("clicked", self._on_show_more)
        self._browse_box.append(self._more_button)

        box.append(self._browse_box)

        self._search_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        self._search_box.set_visible(False)
        self._search_status = Gtk.Label(label="")
        self._search_status.set_xalign(0.0)
        self._search_status.set_wrap(True)
        self._search_status.add_css_class("dim-label")
        self._search_box.append(self._search_status)
        self._search_grid = self._new_card_grid()
        self._search_box.append(self._search_grid)
        box.append(self._search_box)

        return self._scrolled(box)

    # ───────────────────────────── Aba Remover ──────────────────────────────

    def _build_remove_page(self) -> Gtk.Widget:
        box = self._content_box()
        box.append(
            self._section_title(
                "Aplicativos instalados",
                "Desinstala o pacote com pacman -Rns, incluindo dependências "
                "não usadas e configurações do sistema.",
            )
        )

        self._remove_search_entry = Gtk.SearchEntry()
        self._remove_search_entry.set_placeholder_text("Filtrar aplicativos instalados")
        self._remove_search_entry.connect(
            "search-changed", lambda *_: self._render_remove()
        )
        box.append(self._remove_search_entry)

        self._remove_status = Gtk.Label(label="")
        self._remove_status.set_xalign(0.0)
        self._remove_status.add_css_class("dim-label")
        self._remove_status.add_css_class("caption")
        box.append(self._remove_status)

        self._remove_grid = self._new_card_grid()
        box.append(self._remove_grid)

        self._remove_empty = Gtk.Label(
            label="Nenhum aplicativo gráfico instalado foi encontrado."
        )
        self._remove_empty.set_xalign(0.0)
        self._remove_empty.set_wrap(True)
        self._remove_empty.add_css_class("dim-label")
        self._remove_empty.set_visible(False)
        box.append(self._remove_empty)

        return self._scrolled(box)

    # ──────────────────────────── Aba AppImages ─────────────────────────────

    def _build_appimages_page(self) -> Gtk.Widget:
        box = self._content_box()

        group = Adw.PreferencesGroup(
            title="Integração de AppImages",
            description=(
                "Reproduz a estrutura do Gear Lever mesmo sem ele instalado: "
                "pasta própria, ícone em .icons/ e .desktop com "
                "DESKTOPINTEGRATION=1."
            ),
        )
        self._gearlever_switch = Adw.SwitchRow(
            title="Integrar no estilo Gear Lever",
            subtitle="Preparando pasta...",
        )
        self._gearlever_switch.connect("notify::active", self._on_gearlever_toggled)
        group.add(self._gearlever_switch)

        self._drop_row = Adw.ActionRow(
            title="Instalar AppImage avulso",
            subtitle="Arraste um .AppImage para cá ou escolha o arquivo",
        )
        drop_target = Gtk.DropTarget.new(Gio.File, Gdk.DragAction.COPY)
        drop_target.connect("drop", self._on_appimage_drop)
        self._drop_row.add_controller(drop_target)
        choose_btn = Gtk.Button(label="Escolher arquivo")
        choose_btn.connect("clicked", self._on_choose_appimage)
        self._drop_row.add_suffix(choose_btn)
        group.add(self._drop_row)
        box.append(group)

        box.append(
            self._section_title(
                "AppImages do catálogo",
                "Downloads oficiais com integração automática ao menu.",
            )
        )
        self._appimage_catalog_grid = self._new_card_grid()
        box.append(self._appimage_catalog_grid)

        self._appimage_installed_title = self._section_title(
            "AppImages instalados",
            "Remova o AppImage, o atalho do menu e os ícones locais.",
        )
        box.append(self._appimage_installed_title)
        self._appimage_installed_grid = self._new_card_grid()
        box.append(self._appimage_installed_grid)
        self._appimage_installed_empty = Gtk.Label(
            label="Nenhum AppImage integrado ao menu do usuário."
        )
        self._appimage_installed_empty.set_xalign(0.0)
        self._appimage_installed_empty.set_wrap(True)
        self._appimage_installed_empty.add_css_class("dim-label")
        self._appimage_installed_empty.set_visible(False)
        box.append(self._appimage_installed_empty)

        return self._scrolled(box)

    # ───────────────────────────── Cartões ──────────────────────────────────

    def _badge_text(self, app: store_mod.StoreApp) -> str:
        if app.installed:
            return "Instalado"
        if app.source == "aur":
            return "AUR"
        if app.source == "appimage":
            return "AppImage"
        return app.repository or "Repositório"

    def _make_card(
        self,
        app: store_mod.StoreApp,
        on_activate: Callable[[store_mod.StoreApp], None],
        *,
        subtitle: str | None = None,
        show_remove: bool = False,
    ) -> Gtk.Widget:
        button = Gtk.Button()
        button.add_css_class("flat")
        button.set_hexpand(True)
        button.set_tooltip_text(f"{app.name}\n{app.summary}")
        button.connect("clicked", lambda *_: on_activate(app))

        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        card.add_css_class("card")
        card.set_size_request(-1, 126)
        card.set_margin_top(8)
        card.set_margin_bottom(8)
        card.set_margin_start(8)
        card.set_margin_end(8)

        image = Gtk.Image.new_from_icon_name("application-x-executable")
        image.set_pixel_size(48)
        image.set_halign(Gtk.Align.CENTER)
        card.append(image)
        self._load_icon_into(image, app)

        name = Gtk.Label(label=app.name)
        name.set_xalign(0.5)
        name.set_justify(Gtk.Justification.CENTER)
        name.set_wrap(True)
        name.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        name.set_lines(2)
        name.set_ellipsize(Pango.EllipsizeMode.END)
        name.add_css_class("heading")
        card.append(name)

        summary = Gtk.Label(label=subtitle or app.summary or "Sem descrição")
        summary.set_xalign(0.5)
        summary.set_justify(Gtk.Justification.CENTER)
        summary.set_wrap(True)
        summary.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        summary.set_lines(2)
        summary.set_ellipsize(Pango.EllipsizeMode.END)
        summary.add_css_class("dim-label")
        summary.add_css_class("caption")
        card.append(summary)

        badge = Gtk.Label(label=self._badge_text(app))
        badge.set_halign(Gtk.Align.CENTER)
        badge.add_css_class("caption")
        badge.add_css_class("dim-label")
        if app.installed:
            badge.add_css_class("accent")
        card.append(badge)

        button.set_child(card)

        if not show_remove:
            return button

        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        outer.set_hexpand(True)
        outer.append(button)
        remove_btn = Gtk.Button(label="Desinstalar")
        remove_btn.add_css_class("destructive-action")
        remove_btn.set_margin_start(8)
        remove_btn.set_margin_end(8)
        remove_btn.set_margin_bottom(8)
        remove_btn.set_tooltip_text(f"Remover {app.pkgname} com pacman -Rns")
        remove_btn.connect("clicked", lambda *_: self._confirm_remove(app))
        outer.append(remove_btn)
        return outer

    def _load_icon_into(self, image: Gtk.Image, app: store_mod.StoreApp) -> None:
        if app.icon_name:
            display = image.get_display() or Gdk.Display.get_default()
            if display is not None:
                theme = Gtk.IconTheme.get_for_display(display)
                if theme.has_icon(app.icon_name):
                    image.set_from_icon_name(app.icon_name)
                    return

        cached = store_mod.cached_icon_png(app)
        if cached is not None:
            try:
                image.set_from_file(str(cached))
                return
            except Exception:
                pass

        if not app.icon_file:
            return
        source = Path(app.icon_file)
        if not source.is_file():
            return
        if source.suffix.lower() != ".jxl":
            try:
                image.set_from_file(str(source))
            except Exception:
                pass
            return

        future = self._executor.submit(store_mod.icon_png, app)
        future.add_done_callback(
            lambda result, widget=image: self._apply_async_icon(widget, result)
        )

    def _apply_async_icon(self, image: Gtk.Image, future: Future[Path | None]) -> None:
        try:
            path = future.result()
        except Exception:
            path = None
        if path is not None:
            GLib.idle_add(self._set_image_file, image, str(path))

    @staticmethod
    def _set_image_file(image: Gtk.Image, path: str) -> bool:
        try:
            image.set_from_file(path)
        except Exception:
            pass
        return GLib.SOURCE_REMOVE

    def _clear_flowbox(self, flow: Gtk.FlowBox) -> None:
        child = flow.get_first_child()
        while child is not None:
            next_child = child.get_next_sibling()
            flow.remove(child)
            child = next_child

    # ─────────────────────────── Estado / atualização ───────────────────────

    def _refresh_state(self) -> bool:
        store_mod.reset_cache()
        self._catalog = store_mod.load_catalog(force=True)
        self._available = [app for app in self._catalog if not app.installed]
        self._installed_apps = [app for app in self._catalog if app.installed]
        self._installed_apps.sort(key=lambda app: app.name.casefold())

        self._render_add_browse()
        self._render_remove()
        self._refresh_appimages()
        self._update_gearlever_subtitle()
        self._update_aur_hint()
        return GLib.SOURCE_REMOVE

    def _on_destroy(self, _widget: Gtk.Widget) -> None:
        self._executor.shutdown(wait=False, cancel_futures=True)

    # ─────────────────────── Adicionar: destaques/categorias ────────────────

    def _render_add_browse(self) -> None:
        catalog_missing = store_mod.catalog_source() != "appstream"
        if catalog_missing:
            self._catalog_banner.set_title(
                "Catálogo de aplicativos não encontrado. A busca por pacotes "
                "continua funcionando."
            )
            self._catalog_banner.set_revealed(True)
        else:
            self._catalog_banner.set_revealed(False)

        self._clear_grid(self._featured_grid)
        featured = store_mod.featured_apps(self._catalog, limit=12)
        for app in featured:
            self._append_card(
                self._featured_grid,
                self._make_card(app, self._show_app_detail),
            )
        self._featured_grid.set_visible(bool(featured))

        groups = store_mod.category_groups(self._available)
        self._category_map = {label: apps for label, apps in groups}
        self._category_map["Todos"] = list(self._available)

        labels = [label for label, _ in groups] + ["Todos"]
        if self._category not in labels:
            self._category = "Todos"
        self._build_category_chips(labels)
        self._render_category()

    def _build_category_chips(self, labels: list[str]) -> None:
        self._building_categories = True
        self._clear_flowbox(self._category_chips)

        first: Gtk.ToggleButton | None = None
        for label in labels:
            button = Gtk.ToggleButton(label=label)
            button.add_css_class("pill")
            button.add_css_class("caption")
            button.set_active(label == self._category)
            if first is None:
                first = button
            else:
                button.set_group(first)
            button.connect("toggled", self._on_category_toggled, label)
            self._category_chips.append(button)
        self._building_categories = False

    def _on_category_toggled(
        self, button: Gtk.ToggleButton, label: str
    ) -> None:
        if self._building_categories or not button.get_active():
            return
        self._category = label
        self._category_limit = _CATEGORY_PAGE
        self._render_category()

    def _render_category(self) -> None:
        if self._category == "Todos":
            apps = list(self._available)
            title = "Todos os aplicativos"
        else:
            apps = list(self._category_map.get(self._category, []))
            title = self._category

        self._category_apps = apps
        self._category_title.set_text(title)
        self._category_count.set_text(
            f"{len(apps)} aplicativo(s)" if apps else ""
        )
        self._render_category_grid()

    def _render_category_grid(self) -> None:
        self._clear_grid(self._category_grid)
        for app in self._category_apps[: self._category_limit]:
            self._append_card(
                self._category_grid,
                self._make_card(app, self._show_app_detail),
            )
        self._category_grid.set_visible(bool(self._category_apps))
        self._more_button.set_visible(
            len(self._category_apps) > self._category_limit
        )

    def _on_show_more(self, _button: Gtk.Button) -> None:
        self._category_limit += _CATEGORY_PAGE
        self._render_category_grid()

    def _on_banner_clicked(self, _banner: Adw.Banner) -> None:
        alert = Adw.AlertDialog.new(
            "Catálogo AppStream opcional",
            "A loja usa o catálogo AppStream para mostrar nomes, descrições, "
            "categorias e ícones. Ele não é obrigatório: sem ele, a busca por "
            "pacotes e a remoção de aplicativos continuam funcionando.\n\n"
            f"Para habilitar a loja completa:\n{store_mod.APPSTREAM_INSTALL_HINT}",
        )
        alert.add_response("ok", "OK")
        alert.present(self.get_root())

    # ─────────────────────────── Busca de pacotes ───────────────────────────

    def _on_aur_toggled(self, switch: Gtk.Switch, _param: object) -> None:
        self._aur_enabled = switch.get_active()
        self._update_aur_hint()
        query = self._add_search_entry.get_text().strip()
        if query:
            self._start_search()

    def _update_aur_hint(self) -> None:
        helper = detect_aur_helper()
        if not self._aur_enabled:
            self._aur_hint.set_text("Busca apenas nos repositórios oficiais.")
            return
        if helper:
            self._aur_hint.set_text(
                f"AUR ativado — helper detectado: {helper}. O AUR é mantido "
                "pela comunidade e não é auditado oficialmente."
            )
        else:
            self._aur_hint.set_text(
                "AUR ativado — nenhum helper instalado; paru será instalado "
                "na primeira instalação de um pacote AUR."
            )

    def _on_search_changed(self, entry: Gtk.SearchEntry) -> None:
        if self._search_timeout_id:
            GLib.source_remove(self._search_timeout_id)
            self._search_timeout_id = 0
        query = entry.get_text().strip()
        if not query:
            self._search_generation += 1
            self._searching = False
            self._add_spinner.stop()
            self._add_spinner.set_visible(False)
            self._clear_grid(self._search_grid)
            self._search_box.set_visible(False)
            self._browse_box.set_visible(True)
            self._category_chips.set_visible(True)
            return
        self._search_timeout_id = GLib.timeout_add(350, self._start_search)

    def _start_search(self) -> bool:
        self._search_timeout_id = 0
        query = self._add_search_entry.get_text().strip()
        if not query:
            return GLib.SOURCE_REMOVE

        # Garante que o catálogo seja carregado na thread principal antes de
        # entregar a busca remota a uma thread de trabalho.
        store_mod.load_catalog()

        self._search_generation += 1
        generation = self._search_generation
        self._searching = True
        self._add_spinner.set_visible(True)
        self._add_spinner.start()
        self._search_status.set_text("Buscando aplicativos e pacotes...")
        self._search_box.set_visible(True)
        self._browse_box.set_visible(False)
        self._category_chips.set_visible(False)
        self._clear_grid(self._search_grid)

        def worker() -> None:
            results = store_mod.search_packages(
                query, include_aur=self._aur_enabled
            )
            GLib.idle_add(self._finish_search, generation, results)

        threading.Thread(target=worker, daemon=True).start()
        return GLib.SOURCE_REMOVE

    def _finish_search(
        self, generation: int, results: list[store_mod.StoreApp]
    ) -> bool:
        if generation != self._search_generation:
            return GLib.SOURCE_REMOVE
        self._searching = False
        self._add_spinner.stop()
        self._add_spinner.set_visible(False)
        self._clear_grid(self._search_grid)

        if not results:
            suffix = " no AUR" if self._aur_enabled else ""
            self._search_status.set_text(
                f"Nenhum aplicativo ou pacote encontrado{suffix}."
            )
            return GLib.SOURCE_REMOVE

        shown = results[:_SEARCH_LIMIT]
        for app in shown:
            self._append_card(
                self._search_grid,
                self._make_card(app, self._show_app_detail),
            )
        count = len(results)
        text = f"{count} resultado(s)"
        if count > len(shown):
            text += f" — mostrando os primeiros {len(shown)}"
        if self._aur_enabled:
            text += " — AUR incluído"
        self._search_status.set_text(text)
        return GLib.SOURCE_REMOVE

    # ────────────────────── Detalhes / instalar / remover ───────────────────

    def _show_app_detail(self, app: store_mod.StoreApp) -> None:
        dialog = Adw.Dialog()
        dialog.set_title(app.name)
        dialog.set_content_width(520)
        dialog.set_content_height(560)

        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()
        header.set_show_end_title_buttons(False)
        toolbar.add_top_bar(header)

        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        content.set_margin_top(22)
        content.set_margin_bottom(22)
        content.set_margin_start(22)
        content.set_margin_end(22)

        image = Gtk.Image.new_from_icon_name("application-x-executable")
        image.set_pixel_size(96)
        image.set_halign(Gtk.Align.CENTER)
        self._load_icon_into(image, app)
        content.append(image)

        name = Gtk.Label(label=app.name)
        name.add_css_class("title-1")
        name.set_wrap(True)
        name.set_justify(Gtk.Justification.CENTER)
        name.set_xalign(0.5)
        content.append(name)

        summary = Gtk.Label(label=app.summary or "Sem descrição")
        summary.add_css_class("dim-label")
        summary.set_wrap(True)
        summary.set_justify(Gtk.Justification.CENTER)
        summary.set_xalign(0.5)
        content.append(summary)

        badges = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        badges.set_halign(Gtk.Align.CENTER)
        category_text = (
            "" if app.source == "appimage" else store_mod.category_label(app.categories)
        )
        for text in (
            self._badge_text(app),
            app.pkgname,
            category_text,
        ):
            if not text:
                continue
            label = Gtk.Label(label=text)
            label.add_css_class("caption")
            label.add_css_class("dim-label")
            badges.append(label)
        content.append(badges)

        if app.description:
            description = Gtk.Label(label=app.description)
            description.set_wrap(True)
            description.set_xalign(0.0)
            description.set_selectable(True)
            description.add_css_class("body")
            content.append(description)

        if app.source == "aur":
            warning = Gtk.Label(
                label=(
                    "Pacote do AUR: o PKGBUILD é mantido pela comunidade. "
                    "A instalação usa paru/yay e pode compilar dependências."
                )
            )
            warning.set_wrap(True)
            warning.set_xalign(0.0)
            warning.add_css_class("caption")
            warning.add_css_class("dim-label")
            content.append(warning)

        scroll.set_child(content)
        toolbar.set_content(scroll)

        footer = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        footer.set_margin_top(8)
        footer.set_margin_bottom(8)
        footer.set_margin_start(12)
        footer.set_margin_end(12)
        footer.set_halign(Gtk.Align.END)

        close_btn = Gtk.Button(label="Fechar")
        close_btn.connect("clicked", lambda *_: dialog.close())
        footer.append(close_btn)

        if app.installed:
            action = Gtk.Button(label="Desinstalar")
            action.add_css_class("destructive-action")
            action.connect(
                "clicked",
                lambda *_: (dialog.close(), self._confirm_remove(app)),
            )
        else:
            action = Gtk.Button(label="Instalar")
            action.add_css_class("suggested-action")
            action.connect(
                "clicked",
                lambda *_: (dialog.close(), self._install_app(app)),
            )
        footer.append(action)

        toolbar.add_bottom_bar(footer)
        dialog.set_child(toolbar)
        dialog.present(self.get_root())

    def _privileged_plan(self, title: str, task: PrivilegedTask) -> ExecutionPlan:
        return ExecutionPlan(
            title=title,
            stages=[PrivilegedBatch(title=title, tasks=[task])],
        )

    def _build_install_plan(self, app: store_mod.StoreApp) -> ExecutionPlan:
        return self._privileged_plan(
            f"Instalar {app.name}",
            PrivilegedTask(
                "pacman_install",
                f"Instalar {app.pkgname} via pacman",
                {"packages": [app.pkgname]},
            ),
        )

    def _build_remove_plan(self, app: store_mod.StoreApp) -> ExecutionPlan:
        return self._privileged_plan(
            f"Desinstalar {app.name}",
            PrivilegedTask(
                "pacman_remove",
                f"Remover {app.pkgname} via pacman -Rns",
                {"packages": [app.pkgname]},
            ),
        )

    def _install_app(self, app: store_mod.StoreApp) -> None:
        if app.source == "appimage":
            plan = self._build_appimage_plan(app.pkgname)
        elif app.source == "aur":
            plan = self._build_aur_plan(app)
        else:
            plan = self._build_install_plan(app)
        if plan is None:
            self._show_alert(
                "Não foi possível instalar",
                f"Não há um instalador disponível para {app.name}.",
            )
            return
        self._run_plan(plan)

    def _build_aur_plan(self, app: store_mod.StoreApp) -> ExecutionPlan:
        pkgname = app.pkgname

        def stage(logger: TaskLogger) -> None:
            helper = detect_aur_helper() or aur_mod.install_aur_helper(
                "paru", logger=logger
            )
            if not helper:
                raise RuntimeError(
                    "Não foi possível instalar um helper AUR (paru/yay). "
                    "Verifique base-devel, git e a conexão com os repositórios."
                )
            if aur_mod.aur_install([pkgname], helper=helper, logger=logger) != 0:
                raise RuntimeError(f"Falha ao instalar o pacote AUR {pkgname}.")

        return ExecutionPlan(
            title=f"Instalar {app.name} (AUR)",
            stages=[UserStep(title=f"AUR: {pkgname}", fn=stage)],
        )

    def _confirm_remove(self, app: store_mod.StoreApp) -> None:
        alert = Adw.AlertDialog.new(
            f"Desinstalar {app.name}?",
            f"O pacote {app.pkgname} será removido com pacman -Rns. "
            "Dependências não usadas e configurações do sistema também podem "
            "ser removidas. Arquivos pessoais não são apagados.",
        )
        alert.add_response("cancel", "Cancelar")
        alert.add_response("remove", "Desinstalar")
        alert.set_response_appearance("remove", Adw.ResponseAppearance.DESTRUCTIVE)
        alert.set_default_response("cancel")
        alert.set_close_response("cancel")

        def on_response(_dialog: Adw.AlertDialog, response: str) -> None:
            if response != "remove":
                return
            self._run_plan(self._build_remove_plan(app))

        alert.connect("response", on_response)
        alert.present(self.get_root())

    def _run_plan(self, plan: ExecutionPlan) -> None:
        dialog = ExecutionDialog(plan)

        def after(_ok: bool) -> bool:
            self._refresh_state()
            return GLib.SOURCE_REMOVE

        dialog.start(self.get_root(), on_complete=lambda ok: GLib.idle_add(after, ok))

    def _show_alert(self, title: str, body: str) -> None:
        alert = Adw.AlertDialog.new(title, body)
        alert.add_response("ok", "OK")
        alert.present(self.get_root())

    # ───────────────────────────── Remover ──────────────────────────────────

    def _render_remove(self) -> None:
        query = self._remove_search_entry.get_text().strip().casefold()
        apps = self._installed_apps
        if query:
            apps = [
                app
                for app in apps
                if query in app.name.casefold()
                or query in app.pkgname.casefold()
                or query in app.summary.casefold()
            ]
        self._clear_grid(self._remove_grid)
        for app in apps:
            self._append_card(
                self._remove_grid,
                self._make_card(app, self._show_app_detail, show_remove=True),
            )
        self._remove_grid.set_visible(bool(apps))
        self._remove_empty.set_visible(not apps)
        if query:
            self._remove_status.set_text(f"{len(apps)} resultado(s)")
        else:
            self._remove_status.set_text(
                f"{len(apps)} aplicativo(s) gráfico(s) instalado(s)"
            )

    # ──────────────────────────── AppImages ─────────────────────────────────

    def _on_gearlever_toggled(self, row: Adw.SwitchRow, *_: object) -> None:
        if self._gearlever_updating:
            return
        self._gearlever_user_changed = True
        self._update_gearlever_subtitle()

    def _update_gearlever_subtitle(self) -> None:
        self._gearlever_detected = gearlever_mod.is_available()
        if not self._gearlever_user_changed:
            self._gearlever_updating = True
            self._gearlever_switch.set_active(True)
            self._gearlever_updating = False
        if self._gearlever_switch.get_active():
            suffix = (
                " (Gear Lever AUR detectado)"
                if self._gearlever_detected
                else " (padrão; Gear Lever não instalado)"
            )
            self._gearlever_switch.set_subtitle(
                f"Pasta deste usuário: {gearlever_mod.appimages_dir()} • "
                f"DESKTOPINTEGRATION=1{suffix}"
            )
        else:
            self._gearlever_switch.set_subtitle(
                "Será usada a integração padrão (ícone + .desktop)"
            )

    def _refresh_appimages(self) -> None:
        self._drop_row.set_subtitle(
            "Arraste um .AppImage para cá ou escolha o arquivo"
        )
        self._render_appimage_catalog()
        self._render_installed_appimages()

    def _catalog_appimage_items(self) -> list[PackageItem]:
        return [
            item
            for item in OPTIONAL_PACKAGES
            if item.source == "appimage"
            and item.name in appimages_mod.APPIMAGE_INSTALLERS
        ]

    def _render_appimage_catalog(self) -> None:
        self._clear_grid(self._appimage_catalog_grid)
        for item in self._catalog_appimage_items():
            app = store_mod.StoreApp(
                name=APPIMAGE_NAMES.get(
                    item.name, item.name.replace("-", " ").title()
                ),
                summary=item.description,
                pkgname=item.name,
                source="appimage",
                icon_name=APPIMAGE_ICONS.get(
                    item.name, "application-x-executable"
                ),
                categories=(item.category,),
            )
            self._append_card(
                self._appimage_catalog_grid,
                self._make_card(app, self._show_catalog_appimage_detail),
            )

    def _render_installed_appimages(self) -> None:
        self._appimage_entries = appimages_mod.list_installed_appimages()
        self._clear_grid(self._appimage_installed_grid)
        for entry in self._appimage_entries:
            icon_name = entry.icon if entry.icon and not entry.icon.startswith("/") else ""
            icon_file = entry.icon if entry.icon.startswith("/") else ""
            app = store_mod.StoreApp(
                name=entry.name,
                summary="AppImage integrado ao menu do usuário",
                pkgname=str(entry.path),
                source="appimage",
                icon_name=icon_name,
                icon_file=icon_file,
                installed=True,
            )
            self._append_card(
                self._appimage_installed_grid,
                self._make_card(
                    app,
                    lambda _app, item=entry: self._show_installed_appimage_detail(item),
                    subtitle=entry.path.name,
                ),
            )
        self._appimage_installed_grid.set_visible(bool(self._appimage_entries))
        self._appimage_installed_empty.set_visible(not self._appimage_entries)

    def _show_catalog_appimage_detail(self, app: store_mod.StoreApp) -> None:
        self._show_app_detail(app)

    def _build_appimage_plan(self, pkgname: str) -> ExecutionPlan | None:
        installer = appimages_mod.APPIMAGE_INSTALLERS.get(pkgname)
        if installer is None:
            return None
        use_gearlever = self._gearlever_switch.get_active()

        def stage(logger: TaskLogger) -> None:
            ok = installer(logger, use_gearlever=use_gearlever)
            if not ok:
                raise RuntimeError(f"Falha ao instalar o AppImage {pkgname}.")

        suffix = " (estilo Gear Lever)" if use_gearlever else ""
        return ExecutionPlan(
            title=f"Instalar AppImage: {pkgname}{suffix}",
            stages=[UserStep(title=f"AppImage: {pkgname}{suffix}", fn=stage)],
        )

    def _show_installed_appimage_detail(
        self, entry: appimages_mod.InstalledAppImage
    ) -> None:
        alert = Adw.AlertDialog.new(
            f"Remover {entry.name}?",
            f"O AppImage será apagado de:\n{entry.path}\n\n"
            "O atalho do menu, os ícones locais e o registro do Gear Lever "
            "também serão removidos.",
        )
        alert.add_response("cancel", "Cancelar")
        alert.add_response("remove", "Remover")
        alert.set_response_appearance("remove", Adw.ResponseAppearance.DESTRUCTIVE)
        alert.set_default_response("cancel")
        alert.set_close_response("cancel")

        def on_response(_dialog: Adw.AlertDialog, response: str) -> None:
            if response != "remove":
                return
            self._run_plan(self._build_appimage_remove_plan(entry))

        alert.connect("response", on_response)
        alert.present(self.get_root())

    def _build_appimage_remove_plan(
        self, entry: appimages_mod.InstalledAppImage
    ) -> ExecutionPlan:
        def stage(logger: TaskLogger) -> None:
            if not appimages_mod.remove_appimage(entry, logger):
                raise RuntimeError(f"Falha ao remover o AppImage {entry.name}.")

        return ExecutionPlan(
            title=f"Remover AppImage: {entry.name}",
            stages=[UserStep(title=f"Remover {entry.name}", fn=stage)],
        )

    def _on_appimage_drop(
        self, _target: Gtk.DropTarget, gio_file: Gio.File, *_: object
    ) -> None:
        path = gio_file.get_path()
        if path:
            self._queue_appimage(Path(path))

    def _on_choose_appimage(self, *_: object) -> None:
        dialog = Gtk.FileDialog(title="Escolher AppImage")
        file_filter = Gtk.FileFilter()
        file_filter.add_pattern("*.AppImage")
        file_filter.add_pattern("*.appimage")
        dialog.set_default_filter(file_filter)
        dialog.open(self.get_root(), None, self._on_appimage_chosen)

    def _on_appimage_chosen(self, dialog: Gtk.FileDialog, result: object) -> None:
        try:
            gio_file = dialog.open_finish(result)
        except Exception:
            return
        path = gio_file.get_path()
        if path:
            self._queue_appimage(Path(path))

    def _queue_appimage(self, path: Path) -> None:
        if path.suffix.lower() != ".appimage" or not path.is_file():
            self._drop_row.set_subtitle("Arquivo inválido — escolha um .AppImage")
            return
        self._drop_row.set_subtitle(f"Instalando {path.name}...")
        plan = self._build_appimage_file_plan([path])
        self._run_plan(plan)

    def _build_appimage_file_plan(self, paths: list[Path]) -> ExecutionPlan:
        use_gearlever = self._gearlever_switch.get_active()
        items = list(paths)

        def stage(logger: TaskLogger) -> None:
            total = len(items)
            for index, source in enumerate(items, 1):
                logger.set_progress(
                    (index - 1) / total,
                    f"AppImage avulso {index}/{total}: {source.name}",
                )
                ok = appimages_mod.install_appimage_file(
                    source, logger, use_gearlever=use_gearlever
                )
                if not ok:
                    logger.warn(f"Falha ao instalar AppImage avulso: {source}")

        suffix = " (estilo Gear Lever)" if use_gearlever else ""
        return ExecutionPlan(
            title=f"AppImages avulsos ({len(items)}){suffix}",
            stages=[
                UserStep(
                    title=f"AppImages avulsos ({len(items)}){suffix}",
                    fn=stage,
                )
            ],
        )
