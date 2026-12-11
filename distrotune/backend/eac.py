"""Easy Anti-Cheat Linux v2 (CachyOS): detecção e planos de execução.

O CachyOS fornece o script ``eac-setup`` (pacote ``cachyos-settings``) e o
``eac-status``. Esta camada só detecta o ambiente sem root e monta os planos
que a página usa; toda alteração real passa por ``pkexec``.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

from distrotune.backend import distro as distro_mod
from distrotune.backend.runner import ExecutionPlan, PrivilegedBatch, PrivilegedTask

EFI_GLOBAL_GUID = "8be4df61-93ca-11d2-aa0d-00e098032b8c"
EFIVAR_DIR = Path("/sys/firmware/efi/efivars")
EFI_DIR = Path("/sys/firmware/efi")
TPM_VERSION_FILE = Path("/sys/class/tpm/tpm0/tpm_version_major")
ACPI_TABLES_DIR = Path("/sys/firmware/acpi/tables")
MODULES_DIR = Path("/usr/lib/modules")
DMI_PRODUCT_FILE = Path("/sys/devices/virtual/dmi/id/product_name")
SIGNED_SYSTEMD_BOOT = Path("/usr/lib/systemd/boot/efi/systemd-bootx64.efi.signed")
EAC_CA_FILE = Path("/usr/share/cachyos-eac/cachyos-eac-ca.crt")
EAC_LAUNCHER = Path("/usr/local/share/applications/cachyos-eac-boot.desktop")

WIKI_URL = "https://wiki.cachyos.org/configuration/easy_anti_cheat/"

# Marcadores que o worker privilegiado grava no log do eac-status.
STATUS_OK_MARKER = "[EAC-STATUS] APROVADO"
STATUS_FAIL_MARKER = "[EAC-STATUS] REPROVADO"

# Rótulos de entradas de firmware usados pelos boot managers suportados.
_BOOT_MANAGERS: tuple[tuple[str, str], ...] = (
    ("limine", "limine"),
    ("refind", "refind"),
    ("grub", "grub"),
    ("systemd", "systemd-boot"),
)

MANAGER_LABELS: dict[str, str] = {
    "limine": "Limine",
    "refind": "rEFInd",
    "grub": "GRUB",
    "systemd-boot": "systemd-boot",
}


@dataclass(frozen=True)
class EacEnvironment:
    """Estado detectado sem privilégios para a página EAC."""

    cachyos: bool
    uefi: bool
    tpm2: bool
    iommu: bool
    secure_boot: bool | None
    setup_mode: bool | None
    steam_deck: bool
    setup_available: bool
    status_available: bool
    kernel_installed: bool
    firmware_entry: bool
    boot_manager: str
    signed_boot: bool = False
    ca_installed: bool = False
    launcher: bool = False

    @property
    def blocker(self) -> str:
        """Motivo que impede executar o eac-setup, ou string vazia."""
        if not self.cachyos:
            return "Disponível apenas no CachyOS."
        if self.steam_deck:
            return (
                "O Steam Deck não é suportado: o firmware não tem Secure Boot "
                "desativável com segurança."
            )
        if not self.uefi:
            return "O sistema não foi iniciado em modo UEFI."
        if not self.setup_available:
            return (
                "eac-setup não encontrado. Instale/atualize o pacote "
                "cachyos-settings."
            )
        if not self.tpm2:
            return "TPM 2.0 não encontrado. Ative o fTPM (AMD) ou PTT (Intel) no firmware."
        if not self.iommu:
            return "IOMMU desativado. Ative AMD-Vi/IOMMU (AMD) ou VT-d (Intel) no firmware."
        return ""

    @property
    def can_setup(self) -> bool:
        return not self.blocker

    @property
    def boot_manager_label(self) -> str:
        return MANAGER_LABELS.get(self.boot_manager, "Desconhecido")

    @property
    def setup_state(self) -> str:
        """Situação aproximada sem root: configured/incomplete/not_configured."""
        if self.kernel_installed and (self.firmware_entry or self.launcher):
            return "configured"
        if any(
            (
                self.kernel_installed,
                self.firmware_entry,
                self.launcher,
                self.signed_boot,
                self.ca_installed,
            )
        ):
            return "incomplete"
        return "not_configured"

    @property
    def firmware_hint(self) -> str:
        """Próximo passo em relação ao Secure Boot, que só o firmware liga."""
        if not self.uefi:
            return "Indisponível: o sistema não foi iniciado em modo UEFI."
        if self.secure_boot is True:
            return (
                "O Secure Boot já está ativado no firmware; não é preciso mexer "
                "na BIOS agora."
            )
        if self.setup_mode is True:
            return (
                "O firmware está em Setup Mode. Rode o eac-setup para inscrever "
                "as chaves; depois use “Abrir firmware”, ative o Secure Boot e "
                "salve."
            )
        if self.secure_boot is False:
            return (
                "O Secure Boot está desativado. Use “Abrir firmware”, entre em "
                "Setup Mode/limpe as chaves, rode o eac-setup e só então ative "
                "o Secure Boot na BIOS."
            )
        return "Não foi possível ler o estado do Secure Boot no firmware."

    @property
    def firmware_steps(self) -> str:
        """Passo a passo exibido antes de reiniciar no firmware."""
        if self.secure_boot is True:
            return (
                "O Secure Boot já está ativado; não é necessário reiniciar no "
                "firmware agora. Use Cancelar e rode o eac-setup ou o Verificar."
            )

        lines = [
            "Salve seus arquivos. Na BIOS/UEFI:",
            "1. Ative o TPM/fTPM (AMD) ou PTT (Intel).",
            "2. Ative IOMMU (AMD-Vi) ou VT-d (Intel).",
            "3. Desative CSM/Legacy, se existir.",
        ]
        if self.setup_mode is True:
            lines += [
                "4. Não ative o Secure Boot ainda; confirme o Setup Mode e "
                "salve (F10).",
                "",
                "Depois de voltar, rode o eac-setup para inscrever as chaves. "
                "Em seguida use “Abrir firmware” de novo e ative o Secure Boot.",
            ]
        else:
            lines += [
                "4. Em Secure Boot, apague/restaure as chaves para entrar em "
                "Setup Mode (deixe o Secure Boot desativado).",
                "5. Salve e saia (F10).",
                "",
                "Depois de voltar, rode o eac-setup; só então volte à BIOS e "
                "ative o Secure Boot.",
            ]
        lines += [
            "",
            "Atenção: mudar as chaves pode pedir a recuperação do BitLocker e "
            "a senha do LUKS.",
        ]
        return "\n".join(lines)


def parse_status_log(text: str) -> bool | None:
    """Lê o veredito gravado pelo handler do eac-status no log."""
    if STATUS_OK_MARKER in text:
        return True
    if STATUS_FAIL_MARKER in text:
        return False
    return None


# ── Retomada após reiniciar no firmware ──────────────────────────────────────
# O app grava este marcador antes de reiniciar na BIOS/UEFI. Ao abrir de novo,
# a página avisa que ficou uma etapa pendente e oferece o próximo passo.

RESUME_MAX_AGE = 6 * 60 * 60  # 6 horas
LEGACY_STATE_DIR = "arch-setup"


def _state_root() -> Path:
    base = os.environ.get("XDG_STATE_HOME", "").strip()
    return Path(base) if base else Path.home() / ".local" / "state"


def resume_file() -> Path:
    """Caminho do marcador de retomada (respeita XDG_STATE_HOME)."""
    return _state_root() / "distrotune" / "eac-resume.json"


def legacy_resume_file() -> Path:
    """Caminho antigo do marcador, lido durante a migração para DistroTune."""
    return _state_root() / LEGACY_STATE_DIR / "eac-resume.json"


def _remove_marker(path: Path) -> None:
    try:
        path.unlink()
    except OSError:
        pass


def _load_resume(path: Path, max_age: float) -> dict | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except OSError:
        return None
    except ValueError:
        _remove_marker(path)
        return None
    created = data.get("created") if isinstance(data, dict) else None
    if not isinstance(created, (int, float)) or isinstance(created, bool):
        _remove_marker(path)
        return None
    if time.time() - created > max_age:
        _remove_marker(path)
        return None
    return data


def write_resume() -> None:
    """Marca que o app vai reiniciar no firmware e deve retomar depois."""
    path = resume_file()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps({"created": time.time()}), encoding="utf-8"
        )
    except OSError:
        pass


def read_resume(max_age: float = RESUME_MAX_AGE) -> dict | None:
    """Devolve o marcador pendente; migra o antigo do arch-setup se existir."""
    path = resume_file()
    data = _load_resume(path, max_age)
    if data is not None:
        return data

    legacy = legacy_resume_file()
    data = _load_resume(legacy, max_age)
    if data is None:
        return None

    # Migração suave: quem reiniciou no firmware pelo nome antigo não perde
    # a retomada.
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(legacy.read_text(encoding="utf-8"), encoding="utf-8")
        legacy.unlink()
    except OSError:
        pass
    return data


def clear_resume() -> None:
    """Remove o marcador novo e o antigo (etapa concluída ou dispensada)."""
    _remove_marker(resume_file())
    _remove_marker(legacy_resume_file())


def read_efivar_bool(name: str, base: Path = EFIVAR_DIR) -> bool | None:
    """Lê um efivar booleano do GUID global (SecureBoot/SetupMode)."""
    path = base / f"{name}-{EFI_GLOBAL_GUID}"
    try:
        data = path.read_bytes()
    except OSError:
        return None
    return len(data) >= 5 and data[4] == 1


def is_tpm2(version_file: Path = TPM_VERSION_FILE) -> bool:
    try:
        return version_file.read_text(encoding="utf-8").strip() == "2"
    except (OSError, UnicodeError):
        return False


def has_iommu(tables_dir: Path = ACPI_TABLES_DIR) -> bool:
    """A IOMMU aparece como tabela ACPI DMAR (Intel) ou IVRS (AMD)."""
    try:
        return any(tables_dir.glob("DMAR*")) or any(tables_dir.glob("IVRS*"))
    except OSError:
        return False


def is_steam_deck(product_file: Path = DMI_PRODUCT_FILE) -> bool:
    try:
        name = product_file.read_text(encoding="utf-8").strip().casefold()
    except (OSError, UnicodeError):
        return False
    return name in {"jupiter", "galileo"} or "steam deck" in name


def kernel_installed(modules_dir: Path = MODULES_DIR) -> bool:
    try:
        return any(
            child.name.endswith("-cachyos-eac")
            for child in modules_dir.iterdir()
        )
    except OSError:
        return False


def _efibootmgr_output() -> str:
    try:
        proc = subprocess.run(
            ["efibootmgr"],
            capture_output=True,
            text=True,
            check=False,
            timeout=5,
        )
        return proc.stdout
    except (OSError, subprocess.TimeoutExpired):
        return ""


def _entry_target(line: str) -> str | None:
    """Texto do rótulo e o caminho do carregador de uma linha ``Boot####``."""
    if not line.startswith("Boot") or "\t" not in line:
        return None
    return line.split("\t", 1)[1]


def boot_manager(output: str | None = None) -> str:
    """Boot manager atual (ou primeiro do BootOrder), só para exibição."""
    if output is None:
        output = _efibootmgr_output()

    entries: dict[str, str] = {}
    current = ""
    order: list[str] = []
    for line in output.splitlines():
        if line.startswith("BootCurrent:"):
            current = line.split(":", 1)[1].strip()
            continue
        if line.startswith("BootOrder:"):
            order = [part.strip() for part in line.split(":", 1)[1].split(",")]
            continue
        if line.startswith("Boot") and len(line) >= 8 and line[4:8].isalnum():
            number = line[4:8]
            target = _entry_target(line)
            if target:
                entries[number] = target

    for number in [current, *order]:
        # O rótulo sozinho engana: o systemd-boot costuma aparecer como
        # "Linux Boot Manager". O caminho do .efi identifica o gerenciador.
        target = entries.get(number, "").casefold()
        if not target or "cachyos-eac" in target:
            continue
        for marker, name in _BOOT_MANAGERS:
            if marker in target:
                return name
    return "Desconhecido"


def firmware_entry_present(output: str | None = None) -> bool:
    if output is None:
        output = _efibootmgr_output()
    return any(
        "cachyos eac" in line.casefold() for line in output.splitlines()
    )


def command_available(name: str) -> bool:
    return shutil.which(name) is not None


def file_present(path: Path) -> bool:
    try:
        return path.is_file()
    except OSError:
        return False


def detect_environment() -> EacEnvironment:
    """Lê o estado atual sem pedir root nem alterar nada."""
    output = _efibootmgr_output()
    return EacEnvironment(
        cachyos=distro_mod.is_cachyos(),
        uefi=EFI_DIR.is_dir(),
        tpm2=is_tpm2(),
        iommu=has_iommu(),
        secure_boot=read_efivar_bool("SecureBoot"),
        setup_mode=read_efivar_bool("SetupMode"),
        steam_deck=is_steam_deck(),
        setup_available=command_available("eac-setup"),
        status_available=command_available("eac-status"),
        kernel_installed=kernel_installed(),
        firmware_entry=firmware_entry_present(output),
        boot_manager=boot_manager(output),
        signed_boot=file_present(SIGNED_SYSTEMD_BOOT),
        ca_installed=file_present(EAC_CA_FILE),
        launcher=file_present(EAC_LAUNCHER),
    )


def _privileged_plan(
    title: str,
    action: str,
    label: str,
    params: dict[str, str] | None = None,
) -> ExecutionPlan:
    return ExecutionPlan(
        title=title,
        stages=[
            PrivilegedBatch(
                title=title,
                tasks=[PrivilegedTask(action, label, dict(params or {}))],
            )
        ],
    )


def setup_plan(boot_manager: str | None = None) -> ExecutionPlan:
    params: dict[str, str] = {}
    if boot_manager in MANAGER_LABELS:
        params["boot_manager"] = boot_manager
    return _privileged_plan(
        "Configurar EAC-V2 (CachyOS)",
        "eac_setup",
        "Executar eac-setup -y",
        params,
    )


def boot_plan() -> ExecutionPlan:
    return _privileged_plan(
        "Reiniciar no modo EAC",
        "eac_boot",
        "Executar eac-setup boot",
    )


def status_plan() -> ExecutionPlan:
    return _privileged_plan(
        "Verificar EAC-V2",
        "eac_status",
        "Executar eac-status",
    )


def firmware_plan() -> ExecutionPlan:
    return _privileged_plan(
        "Reiniciar no firmware (UEFI)",
        "reboot_firmware",
        "systemctl reboot --firmware-setup",
    )
