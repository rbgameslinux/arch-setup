"""Tests for distro detection."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from arch_setup.backend import distro


CACHYOS_RELEASE = """\
NAME="CachyOS Linux"
PRETTY_NAME="CachyOS"
ID=cachyos
ID_LIKE=arch
"""

ARCH_RELEASE = """\
NAME="Arch Linux"
PRETTY_NAME="Arch Linux"
ID=arch
ID_LIKE=arch
"""

ARCH_DERIVATIVE_RELEASE = """\
NAME="Manjaro Linux"
PRETTY_NAME="Manjaro Linux"
ID=manjaro
ID_LIKE=arch
"""


class OsReleaseTests(unittest.TestCase):
    def _write_release(self, text: str) -> Path:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path = Path(directory.name) / "os-release"
        path.write_text(text, encoding="utf-8")
        return path

    def test_parse_os_release_handles_quotes_and_comments(self) -> None:
        data = distro.parse_os_release(
            "# comentário\n"
            'NAME="CachyOS Linux"\n'
            "ID=cachyos\n"
            'ID_LIKE="arch cachyos"\n'
            "\n"
        )
        self.assertEqual(data["NAME"], "CachyOS Linux")
        self.assertEqual(data["ID"], "cachyos")
        self.assertEqual(data["ID_LIKE"], "arch cachyos")

    def test_detect_distro_reads_identity(self) -> None:
        info = distro.detect_distro(self._write_release(CACHYOS_RELEASE))
        self.assertEqual(info.id, "cachyos")
        self.assertEqual(info.id_like, ("arch",))
        self.assertEqual(info.name, "CachyOS")
        self.assertIn("cachyos", info.ids)

    def test_is_cachyos_accepts_id_like(self) -> None:
        path = self._write_release(
            'NAME="Derivada"\nID=outra-distro\nID_LIKE="arch cachyos"\n'
        )
        self.assertTrue(distro.is_cachyos(path))

    def test_is_cachyos_rejects_arch_and_derivatives(self) -> None:
        self.assertFalse(distro.is_cachyos(self._write_release(ARCH_RELEASE)))
        self.assertFalse(
            distro.is_cachyos(self._write_release(ARCH_DERIVATIVE_RELEASE))
        )

    def test_missing_os_release_is_not_cachyos(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            missing = Path(directory) / "os-release-inexistente"
            self.assertFalse(distro.is_cachyos(missing))


if __name__ == "__main__":
    unittest.main()
