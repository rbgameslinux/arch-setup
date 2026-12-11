"""Garante que a identidade pública do app não saia de sincronia."""

from __future__ import annotations

import unittest
from pathlib import Path

from distrotune import APP_ID, APP_NAME, APP_VERSION

ROOT = Path(__file__).resolve().parent.parent


class IdentityTests(unittest.TestCase):
    def _packaging_file(self, name: str) -> Path:
        for path in (ROOT / "packaging" / name, ROOT / name):
            if path.is_file():
                return path
        self.fail(f"arquivo de empacotamento ausente: {name}")

    def test_app_constants(self) -> None:
        self.assertEqual(APP_NAME, "DistroTune")
        self.assertEqual(APP_ID, "io.github.rbgameslinux.DistroTune")
        self.assertEqual(APP_VERSION, "2.1.0")

    def test_desktop_entry_and_icon_match_app_id(self) -> None:
        desktop = self._packaging_file(f"{APP_ID}.desktop")
        self._packaging_file(f"{APP_ID}.svg")

        content = desktop.read_text(encoding="utf-8")
        self.assertIn(f"Name={APP_NAME}", content)
        self.assertIn(f"Icon={APP_ID}", content)
        self.assertIn(f"StartupWMClass={APP_ID}", content)
        self.assertIn("Exec=distrotune", content)

    def test_packaging_name_and_version_match(self) -> None:
        pkgbuild = self._packaging_file("PKGBUILD").read_text(encoding="utf-8")
        self.assertIn("pkgname=distrotune", pkgbuild)
        self.assertIn(f"pkgver={APP_VERSION}", pkgbuild)
        self.assertIn("https://github.com/rbgameslinux/distrotune", pkgbuild)
        self.assertIn("conflicts=('arch-setup')", pkgbuild)
        self.assertIn("replaces=('arch-setup')", pkgbuild)

    def test_installed_wrapper_uses_new_module(self) -> None:
        wrapper = self._packaging_file("distrotune-launcher").read_text(
            encoding="utf-8"
        )
        self.assertIn("/usr/lib/distrotune", wrapper)
        self.assertIn("python3 -m distrotune", wrapper)


if __name__ == "__main__":
    unittest.main()
