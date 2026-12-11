"""Tests for the EAC-V2 CachyOS detection and execution plans."""

from __future__ import annotations

import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import call, patch

from distrotune.backend import eac, privileged
from distrotune.models.catalog import NAV_SECTIONS


class EfivarTests(unittest.TestCase):
    def test_read_efivar_bool(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            path = base / f"SecureBoot-{eac.EFI_GLOBAL_GUID}"
            path.write_bytes(b"\x06\x00\x00\x00\x01")
            self.assertIs(eac.read_efivar_bool("SecureBoot", base), True)
            path.write_bytes(b"\x06\x00\x00\x00\x00")
            self.assertIs(eac.read_efivar_bool("SecureBoot", base), False)
            path.unlink()
            self.assertIsNone(eac.read_efivar_bool("SecureBoot", base))


class HardwareDetectionTests(unittest.TestCase):
    def test_tpm_requires_version_two(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "tpm_version_major"
            path.write_text("2\n", encoding="utf-8")
            self.assertTrue(eac.is_tpm2(path))
            path.write_text("1\n", encoding="utf-8")
            self.assertFalse(eac.is_tpm2(path))
            path.unlink()
            self.assertFalse(eac.is_tpm2(path))

    def test_iommu_accepts_intel_and_amd_tables(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            tables = Path(directory)
            self.assertFalse(eac.has_iommu(tables))
            (tables / "DMAR").write_bytes(b"")
            self.assertTrue(eac.has_iommu(tables))
            (tables / "DMAR").unlink()
            (tables / "IVRS").write_bytes(b"")
            self.assertTrue(eac.has_iommu(tables))

    def test_steam_deck_product_names(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "product_name"
            path.write_text("Jupiter\n", encoding="utf-8")
            self.assertTrue(eac.is_steam_deck(path))
            path.write_text("Galileo\n", encoding="utf-8")
            self.assertTrue(eac.is_steam_deck(path))
            path.write_text("MS-7C95\n", encoding="utf-8")
            self.assertFalse(eac.is_steam_deck(path))

    def test_kernel_installed_checks_module_directories(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            modules = Path(directory)
            (modules / "6.18.0-cachyos").mkdir()
            self.assertFalse(eac.kernel_installed(modules))
            (modules / "7.3.8-1-cachyos-eac").mkdir()
            self.assertTrue(eac.kernel_installed(modules))


class BootManagerParsingTests(unittest.TestCase):
    OUTPUT = """\
BootCurrent: 0000
Timeout: 1 seconds
BootOrder: 0000,0001,0002
Boot0000* Linux Boot Manager\tHD(1,GPT,x)/\\EFI\\SYSTEMD\\SYSTEMD-BOOTX64.EFI
Boot0001* GRUB\tHD(1,GPT,x)/\\EFI\\GRUB\\GRUBX64.EFI
Boot0002* CachyOS EAC\tHD(1,GPT,x)/\\EFI\\cachyos-eac\\systemd-bootx64.efi
"""

    def test_boot_manager_uses_current_entry(self) -> None:
        self.assertEqual(eac.boot_manager(self.OUTPUT), "systemd-boot")

    def test_boot_manager_falls_back_to_order(self) -> None:
        output = self.OUTPUT.replace("BootCurrent: 0000", "BootCurrent: 0009")
        self.assertEqual(eac.boot_manager(output), "systemd-boot")

    def test_firmware_entry_detection(self) -> None:
        self.assertTrue(eac.firmware_entry_present(self.OUTPUT))
        self.assertFalse(eac.firmware_entry_present("Boot0000* Linux\tx"))

    def test_cachyos_nav_entry_exists(self) -> None:
        self.assertIn("eac", {section.key for section in NAV_SECTIONS})

    def _environment(self, **overrides):
        values = {
            "cachyos": True,
            "uefi": True,
            "tpm2": True,
            "iommu": True,
            "secure_boot": True,
            "setup_mode": False,
            "steam_deck": False,
            "setup_available": True,
            "status_available": True,
            "kernel_installed": False,
            "firmware_entry": False,
            "boot_manager": "systemd-boot",
        }
        values.update(overrides)
        return eac.EacEnvironment(**values)

    def test_boot_manager_label_is_friendly(self) -> None:
        self.assertEqual(
            self._environment(boot_manager="refind").boot_manager_label, "rEFInd"
        )

    def test_setup_state_configured_with_kernel_and_entry(self) -> None:
        self.assertEqual(
            self._environment(
                kernel_installed=True, launcher=True
            ).setup_state,
            "configured",
        )
        self.assertEqual(
            self._environment(
                kernel_installed=True, firmware_entry=True
            ).setup_state,
            "configured",
        )

    def test_setup_state_incomplete_with_only_pieces(self) -> None:
        self.assertEqual(
            self._environment(kernel_installed=True).setup_state, "incomplete"
        )
        self.assertEqual(
            self._environment(ca_installed=True).setup_state, "incomplete"
        )

    def test_setup_state_not_configured_without_evidence(self) -> None:
        self.assertEqual(self._environment().setup_state, "not_configured")

    def test_firmware_hint_when_already_enabled(self) -> None:
        self.assertIn(
            "já está ativado",
            self._environment(secure_boot=True, setup_mode=False).firmware_hint,
        )

    def test_firmware_hint_in_setup_mode(self) -> None:
        hint = self._environment(
            secure_boot=False, setup_mode=True
        ).firmware_hint
        self.assertIn("Setup Mode", hint)
        self.assertIn("eac-setup", hint)

    def test_firmware_hint_when_disabled(self) -> None:
        hint = self._environment(
            secure_boot=False, setup_mode=False
        ).firmware_hint
        self.assertIn("desativado", hint)
        self.assertIn("BIOS", hint)

    def test_firmware_steps_when_already_enabled(self) -> None:
        steps = self._environment(secure_boot=True).firmware_steps
        self.assertIn("não é necessário reiniciar", steps)

    def test_firmware_steps_in_setup_mode(self) -> None:
        steps = self._environment(
            secure_boot=False, setup_mode=True
        ).firmware_steps
        self.assertIn("Não ative o Secure Boot ainda", steps)
        self.assertIn("eac-setup", steps)

    def test_firmware_steps_when_disabled(self) -> None:
        steps = self._environment(
            secure_boot=False, setup_mode=False
        ).firmware_steps
        self.assertIn("apague/restaure as chaves", steps)
        self.assertIn("F10", steps)
        self.assertIn("BitLocker", steps)

    def test_parse_status_log(self) -> None:
        self.assertTrue(
            eac.parse_status_log(
                "[12:00:00] [INFO] [EAC-STATUS] APROVADO"
            )
        )
        self.assertFalse(
            eac.parse_status_log(
                "[12:00:00] [AVISO] [EAC-STATUS] REPROVADO (código 1)"
            )
        )
        self.assertIsNone(eac.parse_status_log("executando..."))


class PlanTests(unittest.TestCase):
    def test_each_action_uses_the_expected_privileged_task(self) -> None:
        expected = [
            (eac.setup_plan(), "eac_setup", "Executar eac-setup -y", {}),
            (eac.boot_plan(), "eac_boot", "Executar eac-setup boot", {}),
            (eac.status_plan(), "eac_status", "Executar eac-status", {}),
            (
                eac.firmware_plan(),
                "reboot_firmware",
                "systemctl reboot --firmware-setup",
                {},
            ),
        ]
        for plan, action, label, params in expected:
            task = plan.stages[0].tasks[0]
            self.assertEqual(task.action, action)
            self.assertEqual(task.label, label)
            self.assertEqual(task.params, params)

    def test_setup_plan_forwards_known_boot_manager(self) -> None:
        task = eac.setup_plan("systemd-boot").stages[0].tasks[0]
        self.assertEqual(task.params, {"boot_manager": "systemd-boot"})

    def test_setup_plan_ignores_unknown_boot_manager(self) -> None:
        task = eac.setup_plan("Desconhecido").stages[0].tasks[0]
        self.assertEqual(task.params, {})


class ResumeMarkerTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self._original_resume_file = eac.resume_file
        self._original_legacy_resume_file = eac.legacy_resume_file
        self.path = (
            Path(self._tmp.name) / "distrotune" / "eac-resume.json"
        )
        self.legacy_path = (
            Path(self._tmp.name) / "arch-setup" / "eac-resume.json"
        )
        for name in ("resume_file", "legacy_resume_file"):
            path = self.path if name == "resume_file" else self.legacy_path
            patcher = patch.object(eac, name, return_value=path)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_write_read_clear(self) -> None:
        self.assertIsNone(eac.read_resume())
        eac.write_resume()
        data = eac.read_resume()
        self.assertIsNotNone(data)
        self.assertIn("created", data)
        eac.clear_resume()
        self.assertIsNone(eac.read_resume())

    def test_expired_marker_is_removed(self) -> None:
        eac.write_resume()
        future = time.time() + eac.RESUME_MAX_AGE + 1
        with patch.object(eac.time, "time", return_value=future):
            self.assertIsNone(eac.read_resume())
        self.assertFalse(self.path.exists())

    def test_malformed_marker_is_ignored(self) -> None:
        self.path.parent.mkdir(parents=True)
        self.path.write_text("não é json", encoding="utf-8")
        self.assertIsNone(eac.read_resume())
        self.assertFalse(self.path.exists())
        self.path.write_text('{"created": "ontem"}', encoding="utf-8")
        self.assertIsNone(eac.read_resume())
        self.assertFalse(self.path.exists())

    def test_resume_file_respects_xdg_state_home(self) -> None:
        with patch.dict(os.environ, {"XDG_STATE_HOME": "/tmp/xdg-state"}):
            self.assertEqual(
                self._original_resume_file(),
                Path("/tmp/xdg-state/distrotune/eac-resume.json"),
            )
            self.assertEqual(
                self._original_legacy_resume_file(),
                Path("/tmp/xdg-state/arch-setup/eac-resume.json"),
            )

    def test_legacy_marker_is_migrated(self) -> None:
        self.legacy_path.parent.mkdir(parents=True)
        self.legacy_path.write_text(
            '{"created": %f}' % time.time(), encoding="utf-8"
        )
        self.assertIsNotNone(eac.read_resume())
        self.assertTrue(self.path.exists())
        self.assertFalse(self.legacy_path.exists())

    def test_clear_removes_legacy_marker_too(self) -> None:
        self.legacy_path.parent.mkdir(parents=True)
        self.legacy_path.write_text(
            '{"created": %f}' % time.time(), encoding="utf-8"
        )
        eac.clear_resume()
        self.assertFalse(self.legacy_path.exists())


class PrivilegedEacTests(unittest.TestCase):
    def test_setup_rejects_non_cachyos(self) -> None:
        with patch.object(privileged, "_is_cachyos", return_value=False):
            with self.assertRaises(privileged.PrivilegedError):
                privileged.handle_eac_setup({}, dry_run=True)

    def test_setup_rejects_steam_deck(self) -> None:
        with (
            patch.object(privileged, "_is_cachyos", return_value=True),
            patch.object(privileged, "_is_steam_deck", return_value=True),
        ):
            with self.assertRaises(privileged.PrivilegedError):
                privileged.handle_eac_setup({}, dry_run=True)

    def test_setup_requires_the_script(self) -> None:
        with (
            patch.object(privileged, "_is_cachyos", return_value=True),
            patch.object(privileged, "_is_steam_deck", return_value=False),
            patch.object(privileged.shutil, "which", return_value=None),
        ):
            with self.assertRaises(privileged.PrivilegedError):
                privileged.handle_eac_setup({}, dry_run=True)

    def test_setup_invokes_eac_setup_with_yes(self) -> None:
        with (
            patch.object(privileged, "_is_cachyos", return_value=True),
            patch.object(privileged, "_is_steam_deck", return_value=False),
            patch.object(privileged.shutil, "which", return_value="/usr/bin/eac-setup"),
            patch.object(privileged, "run_cmd") as run_cmd,
        ):
            privileged.handle_eac_setup({}, dry_run=False)
            run_cmd.assert_called_once_with(["eac-setup", "-y"], dry_run=False)

    def test_setup_uses_detected_boot_manager(self) -> None:
        with (
            patch.object(privileged, "_is_cachyos", return_value=True),
            patch.object(privileged, "_is_steam_deck", return_value=False),
            patch.object(privileged.shutil, "which", return_value="/usr/bin/eac-setup"),
            patch.object(privileged, "run_cmd") as run_cmd,
        ):
            privileged.handle_eac_setup(
                {"boot_manager": "systemd-boot"}, dry_run=False
            )
            run_cmd.assert_called_once_with(
                ["env", "EAC_BOOT_MANAGER=systemd-boot", "eac-setup", "-y"],
                dry_run=False,
            )

    def test_setup_rejects_invalid_boot_manager(self) -> None:
        with (
            patch.object(privileged, "_is_cachyos", return_value=True),
            patch.object(privileged, "_is_steam_deck", return_value=False),
            patch.object(privileged.shutil, "which", return_value="/usr/bin/eac-setup"),
            patch.object(privileged, "run_cmd") as run_cmd,
        ):
            privileged.handle_eac_setup(
                {"boot_manager": "systemd-boot; reboot"}, dry_run=False
            )
            run_cmd.assert_called_once_with(["eac-setup", "-y"], dry_run=False)

    def test_status_ignores_failed_checks(self) -> None:
        with (
            patch.object(privileged, "_is_cachyos", return_value=True),
            patch.object(privileged, "_is_steam_deck", return_value=False),
            patch.object(privileged.shutil, "which", return_value="/usr/bin/eac-status"),
            patch.object(privileged, "run_cmd", return_value=1) as run_cmd,
        ):
            privileged.handle_eac_status({}, dry_run=False)
            run_cmd.assert_called_once_with(
                ["eac-status"], dry_run=False, check=False
            )

    def test_status_markers_match_the_page_parser(self) -> None:
        self.assertEqual(privileged.EAC_STATUS_OK, eac.STATUS_OK_MARKER)
        self.assertEqual(privileged.EAC_STATUS_FAIL, eac.STATUS_FAIL_MARKER)

    def test_status_logs_approval(self) -> None:
        with (
            patch.object(privileged, "_is_cachyos", return_value=True),
            patch.object(privileged, "_is_steam_deck", return_value=False),
            patch.object(privileged.shutil, "which", return_value="/usr/bin/eac-status"),
            patch.object(privileged, "run_cmd", return_value=0),
            patch.object(privileged, "log_info") as log_info,
        ):
            privileged.handle_eac_status({}, dry_run=False)
            log_info.assert_any_call(privileged.EAC_STATUS_OK)

    def test_status_logs_failure(self) -> None:
        with (
            patch.object(privileged, "_is_cachyos", return_value=True),
            patch.object(privileged, "_is_steam_deck", return_value=False),
            patch.object(privileged.shutil, "which", return_value="/usr/bin/eac-status"),
            patch.object(privileged, "run_cmd", return_value=2),
            patch.object(privileged, "log_warn") as log_warn,
        ):
            privileged.handle_eac_status({}, dry_run=False)
            log_warn.assert_any_call(
                f"{privileged.EAC_STATUS_FAIL} (código 2)"
            )

    def test_dry_run_status_has_no_verdict(self) -> None:
        with (
            patch.object(privileged, "_is_cachyos", return_value=True),
            patch.object(privileged, "_is_steam_deck", return_value=False),
            patch.object(privileged.shutil, "which", return_value="/usr/bin/eac-status"),
            patch.object(privileged, "run_cmd", return_value=0),
            patch.object(privileged, "log_info") as log_info,
        ):
            privileged.handle_eac_status({}, dry_run=True)
            self.assertNotIn(
                call(privileged.EAC_STATUS_OK),
                log_info.call_args_list,
            )


if __name__ == "__main__":
    unittest.main()
