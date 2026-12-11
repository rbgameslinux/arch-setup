"""Testes da página Adicionar/Remover e dos backends que ela usa."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from distrotune.backend import appimages as appimages_mod
from distrotune.backend import gearlever as gearlever_mod
from distrotune.backend import privileged
from distrotune.backend import store as store_mod


class _Logger:
    def __init__(self) -> None:
        self.lines: list[str] = []

    def info(self, message: str) -> None:
        self.lines.append(message)

    def warn(self, message: str) -> None:
        self.lines.append(message)


class PacmanRemoveTests(unittest.TestCase):
    def test_remove_is_registered_and_uses_rns(self) -> None:
        self.assertIs(
            privileged.TASK_HANDLERS["pacman_remove"],
            privileged.handle_pacman_remove,
        )
        with (
            patch.object(privileged, "run_cmd") as run,
            patch.object(privileged, "log_info"),
        ):
            privileged.handle_pacman_remove(
                {"packages": ["gimp"]}, dry_run=True
            )
        run.assert_called_once_with(
            ["pacman", "-Rns", "--noconfirm", "gimp"], dry_run=True
        )

    def test_remove_rejects_invalid_package_name(self) -> None:
        with self.assertRaises(privileged.PrivilegedError):
            privileged.handle_pacman_remove(
                {"packages": ["gimp; rm -rf /"]}, dry_run=True
            )


class AppImageRemoveTests(unittest.TestCase):
    def test_list_and_remove_installed_appimage(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            app_dir = home / ".local" / "share" / "applications"
            icons_dir = home / ".local" / "share" / "icons" / "hicolor"
            appimages_dir = home / "Appimages"
            for folder in (app_dir, icons_dir, appimages_dir / ".icons"):
                folder.mkdir(parents=True)

            appimage = appimages_dir / "demo.appimage"
            appimage.write_bytes(b"#!binary")
            icon = appimages_dir / ".icons" / "demo.png"
            icon.write_bytes(b"png")
            desktop = app_dir / "demo.desktop"
            desktop.write_text(
                "[Desktop Entry]\n"
                "Type=Application\n"
                f"Name=Demo\n"
                f"Exec={appimage} %U\n"
                f"Icon={icon}\n",
                encoding="utf-8",
            )

            with (
                patch.object(appimages_mod, "APP_DIR", app_dir),
                patch.object(appimages_mod, "ICONS_DIR", icons_dir),
                patch.object(gearlever_mod, "icons_dir", return_value=icons_dir),
                patch.object(appimages_mod, "_is_safe_to_delete", return_value=True),
                patch.object(appimages_mod, "_update_desktop_db"),
                patch.object(appimages_mod, "_refresh_icon_cache"),
                patch.object(gearlever_mod, "forget_installed") as forget,
            ):
                entries = appimages_mod.list_installed_appimages()
                self.assertEqual(len(entries), 1)
                entry = entries[0]
                self.assertEqual(entry.name, "Demo")
                self.assertEqual(entry.path, appimage)

                logger = _Logger()
                self.assertTrue(appimages_mod.remove_appimage(entry, logger))

            self.assertFalse(appimage.exists())
            self.assertFalse(desktop.exists())
            self.assertFalse(icon.exists())
            forget.assert_called_once_with(appimage)


class StoreCatalogHelpersTests(unittest.TestCase):
    def _app(self, name: str, pkg: str, categories: tuple[str, ...]) -> store_mod.StoreApp:
        return store_mod.StoreApp(
            name=name,
            summary="x",
            pkgname=pkg,
            categories=categories,
        )

    def test_category_labels_use_first_friendly_group(self) -> None:
        self.assertEqual(
            store_mod.category_label(("Game", "ActionGame")), "Jogos"
        )
        self.assertEqual(
            store_mod.category_label(("Utility", "Science")),
            "Educação & Ciência",
        )
        self.assertEqual(store_mod.category_label(("Unknown",)), "Outros")

    def test_category_groups_omit_empty_buckets_and_sort_by_name(self) -> None:
        apps = [
            self._app("Zed", "zed", ("Development",)),
            self._app("Aurora", "aurora", ("Game",)),
            self._app("Editor", "editor", ("Office",)),
        ]
        groups = dict(store_mod.category_groups(apps))
        self.assertEqual([a.name for a in groups["Jogos"]], ["Aurora"])
        self.assertEqual([a.name for a in groups["Desenvolvimento"]], ["Zed"])
        self.assertNotIn("Internet", groups)

    def test_dedupe_keeps_one_card_per_package(self) -> None:
        apps = [
            self._app("GIMP", "gimp", ("Graphics",)),
            self._app("GNU Image Manipulation Program", "gimp", ("Graphics",)),
        ]
        result = store_mod._dedupe_by_package(apps)
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0].name, "GIMP")


class StorePlanTests(unittest.TestCase):
    @unittest.skipUnless(
        bool(
            __import__("os").environ.get("DISPLAY")
            or __import__("os").environ.get("WAYLAND_DISPLAY")
        ),
        "Sem display gráfico disponível",
    )
    def test_remove_plan_uses_pacman_remove(self) -> None:
        try:
            import gi

            gi.require_version("Gtk", "4.0")
            gi.require_version("Adw", "1")
            from gi.repository import Adw, Gtk

            from distrotune.ui.pages.store import AddRemovePage
        except Exception:
            self.skipTest("Sem display gráfico disponível neste ambiente")
            return
        if not Gtk.init_check():
            self.skipTest("Sem display gráfico disponível neste ambiente")
            return
        Adw.init()

        page = AddRemovePage()
        app = store_mod.StoreApp(
            name="GIMP",
            summary="Editor de imagens",
            pkgname="gimp",
            installed=True,
        )
        plan = page._build_remove_plan(app)
        task = plan.stages[0].tasks[0]
        self.assertEqual(task.action, "pacman_remove")
        self.assertEqual(task.params["packages"], ["gimp"])
        self.assertIn("pacman -Rns", task.label)

        install = page._build_install_plan(app).stages[0].tasks[0]
        self.assertEqual(install.action, "pacman_install")
        self.assertEqual(install.params["packages"], ["gimp"])


if __name__ == "__main__":
    unittest.main()
