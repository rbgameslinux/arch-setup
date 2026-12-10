"""Página EAC-V2 CachyOS — automação do ``eac-setup``.

O CachyOS mantém o script ``eac-setup`` no pacote ``cachyos-settings``. A
página só monta os planos e os executa via ``pkexec``; toda a lógica de
Secure Boot, TPM e assinatura continua sendo do script oficial.
"""

from __future__ import annotations

from gi.repository import Adw, GLib, Gtk

from arch_setup.backend import eac as eac_mod
from arch_setup.ui.execution_dialog import ExecutionDialog
from arch_setup.ui.pages import escape_label

_SETUP_WARNING = (
    "O comando roda com -y e não faz perguntas. Ele pode alterar as chaves "
    "Secure Boot e o TPM.\n\n"
    "• O eac-setup é idempotente: se já estiver configurado, ele confere cada "
    "etapa e corrige só o que estiver faltando ou errado.\n"
    "• Tenha a chave de recuperação do BitLocker e a senha do LUKS antes de "
    "continuar.\n"
    "• O Steam Deck não é suportado.\n"
    "• Se você ainda não usa Secure Boot com chaves criadas pelo sbctl, "
    "coloque o firmware em Setup Mode primeiro (botão “Abrir firmware”).\n\n"
    "Deseja executar o eac-setup agora?"
)

_BOOT_WARNING = (
    "O computador vai reiniciar agora no modo EAC para jogos.\n\n"
    "Salve seus arquivos abertos. O próximo reinício volta ao sistema normal."
)

_FIRMWARE_INTRO = (
    "O computador vai reiniciar agora direto no firmware (BIOS/UEFI).\n\n"
    "O app NÃO ativa o Secure Boot sozinho: essa alteração é manual.\n\n"
)

_FIRMWARE_RETURN = (
    "\n\nDepois de salvar e sair da BIOS, o sistema volta normalmente. "
    "ABRA O APP NOVAMENTE: ele lembra desta etapa e mostra o próximo passo "
    "para continuar."
)

_FIRMWARE_FALLBACK = (
    "Salve seus arquivos. Na BIOS/UEFI: ative TPM/fTPM, ative IOMMU "
    "(AMD-Vi/VT-d), desative CSM/Legacy e configure o Secure Boot. Salve e saia. "
    "Depois volte ao sistema e rode o eac-setup."
)


class EacPage(Adw.PreferencesPage):
    """Página de automação do Easy Anti-Cheat Linux v2 no CachyOS."""

    def __init__(self) -> None:
        super().__init__()
        self.set_title("EAC-V2 CachyOS")
        self.set_name("eac")
        self.set_icon_name("security-high-symbolic")

        self._env: eac_mod.EacEnvironment | None = None
        self._status_labels: dict[str, Gtk.Label] = {}
        self._verified: bool | None = None
        self._resume_prompted = False
        self._build_ui()
        GLib.idle_add(self._refresh_state)
        GLib.idle_add(self._maybe_prompt_resume)

    # ─────────────────────────── UI construction ────────────────────────────

    def _build_ui(self) -> None:
        self._resume_group = Adw.PreferencesGroup(title="Retomar")
        resume_row = Adw.ActionRow(title="Você reiniciou para o firmware (BIOS/UEFI)")
        resume_row.set_subtitle("Verificando se ficou uma etapa pendente...")
        self._resume_row = resume_row

        self._resume_continue = Gtk.Button(label="Continuar")
        self._resume_continue.add_css_class("suggested-action")
        self._resume_continue.connect("clicked", self._on_resume_continue)
        resume_row.add_suffix(self._resume_continue)

        resume_dismiss = Gtk.Button(label="Dispensar")
        resume_dismiss.add_css_class("flat")
        resume_dismiss.connect("clicked", self._on_resume_dismiss)
        resume_row.add_suffix(resume_dismiss)

        self._resume_group.add(resume_row)
        self._resume_group.set_visible(False)
        self.add(self._resume_group)

        situation_group = Adw.PreferencesGroup(title="Situação")
        situation_row = Adw.ActionRow(title="Configuração atual")
        situation_value = Gtk.Label()
        situation_value.add_css_class("caption")
        situation_value.add_css_class("dim-label")
        situation_row.add_suffix(situation_value)
        self._situation_row = situation_row
        self._situation_value = situation_value
        situation_group.add(situation_row)

        self._next_step_row = Adw.ActionRow(title="Secure Boot no firmware")
        situation_group.add(self._next_step_row)
        self.add(situation_group)

        self._warning_group = Adw.PreferencesGroup(title="Atenção")
        warning_row = Adw.ActionRow(
            title="Requisito pendente",
            subtitle="Verificando o sistema...",
        )
        warning_row.add_css_class("error")
        self._warning_row = warning_row
        self._warning_group.add(warning_row)
        self._warning_group.set_visible(False)
        self.add(self._warning_group)

        status_group = Adw.PreferencesGroup(
            title="Estado do sistema",
            description=(
                "Detecção sem root. O eac-setup faz a verificação completa "
                "durante a execução."
            ),
        )
        for key, title in (
            ("distro", "Distribuição"),
            ("uefi", "Modo UEFI"),
            ("tpm", "TPM 2.0"),
            ("iommu", "IOMMU (AMD-Vi / VT-d)"),
            ("secure_boot", "Secure Boot"),
            ("setup_mode", "Setup Mode"),
            ("boot_manager", "Gerenciador de boot"),
            ("kernel", "Kernel EAC (linux-cachyos-eac)"),
            ("entry", "Entrada EAC no firmware"),
            ("verify", "Última verificação (eac-status)"),
        ):
            row = Adw.ActionRow(title=title)
            value = Gtk.Label()
            value.add_css_class("caption")
            value.add_css_class("dim-label")
            row.add_suffix(value)
            self._status_labels[key] = value
            status_group.add(row)
        self.add(status_group)

        actions_group = Adw.PreferencesGroup(
            title="Ações",
            description="Cada ação pede autenticação via pkexec.",
        )
        self._setup_button = self._add_action_row(
            actions_group,
            "Configurar ou reparar (eac-setup)",
            "Executa eac-setup -y: confere cada etapa e refaz só o que estiver "
            "faltando ou errado (kernel, Secure Boot, CA e entrada EAC).",
            "Configurar",
            self._on_setup,
            suggested=True,
        )
        self._boot_button = self._add_action_row(
            actions_group,
            "Reiniciar no modo EAC",
            "Executa eac-setup boot e reinicia uma vez na entrada EAC.",
            "Reiniciar",
            self._on_boot,
        )
        self._status_button = self._add_action_row(
            actions_group,
            "Verificar com eac-status",
            "Confere a configuração completa e grava o veredito na página.",
            "Verificar",
            self._on_status,
        )
        self._firmware_button = self._add_action_row(
            actions_group,
            "Abrir firmware (UEFI)",
            "Reinicia direto no firmware para ativar Secure Boot ou Setup Mode.",
            "Abrir",
            self._on_firmware,
        )
        self.add(actions_group)

        notes = Adw.PreferencesGroup(title="Antes de começar")
        notes.add(
            Adw.ActionRow(
                title="Secure Boot é manual (BIOS/UEFI)",
                subtitle=(
                    "O app não liga o Secure Boot: reinicia direto na BIOS/UEFI "
                    "e mostra os passos. As opções Secure Boot, TPM e IOMMU "
                    "precisam ser alteradas por você e salvas no firmware."
                ),
            )
        )
        notes.add(
            Adw.ActionRow(
                title="BitLocker e LUKS",
                subtitle=(
                    "Alterar as chaves Secure Boot muda o que o TPM mede. "
                    "Tenha a chave de recuperação do BitLocker e a senha do "
                    "LUKS antes de continuar."
                ),
            )
        )
        notes.add(
            Adw.ActionRow(
                title="Steam Deck",
                subtitle=(
                    "Não siga este guia no Steam Deck: o firmware não tem "
                    "Secure Boot desativável com segurança."
                ),
            )
        )
        notes.add(
            Adw.ActionRow(
                title="Boot manager",
                subtitle=(
                    "systemd-boot é o caso simples. Com Limine, rEFInd ou "
                    "GRUB, o eac-setup instala um systemd-boot assinado só "
                    "para o EAC; use sempre o botão “Reiniciar no modo EAC”."
                ),
            )
        )
        notes.add(
            Adw.ActionRow(
                title="Módulos NVIDIA, ZFS e r8125",
                subtitle=(
                    "O eac-setup instala automaticamente os módulos "
                    "linux-cachyos-eac-* correspondentes. Módulos DKMS não "
                    "carregam no boot EAC."
                ),
            )
        )
        notes.add(
            Adw.ActionRow(
                title="Opções do kernel",
                subtitle=(
                    "A entrada EAC usa as opções do boot atual. Se mudar as "
                    "opções do boot normal depois, reinicie e rode o "
                    "eac-setup novamente."
                ),
            )
        )
        link_row = Adw.ActionRow(
            title="Guia oficial do CachyOS",
            subtitle=eac_mod.WIKI_URL,
        )
        link = Gtk.LinkButton(uri=eac_mod.WIKI_URL, label="Abrir guia")
        link.set_valign(Gtk.Align.CENTER)
        link_row.add_suffix(link)
        notes.add(link_row)
        self.add(notes)

    def _add_action_row(
        self,
        group: Adw.PreferencesGroup,
        title: str,
        subtitle: str,
        button_label: str,
        handler,
        *,
        suggested: bool = False,
    ) -> Gtk.Button:
        row = Adw.ActionRow(
            title=escape_label(title),
            subtitle=escape_label(subtitle),
        )
        button = Gtk.Button(label=button_label)
        button.set_valign(Gtk.Align.CENTER)
        if suggested:
            button.add_css_class("suggested-action")
        button.connect("clicked", handler)
        row.add_suffix(button)
        row.set_activatable_widget(button)
        group.add(row)
        return button

    # ────────────────────────────── Detection ──────────────────────────────

    def _set_badge(self, label: Gtk.Label, ok: bool | None, detail: str) -> None:
        label.set_label(detail)
        for css_class in ("success", "error", "dim-label"):
            label.remove_css_class(css_class)
        if ok is None:
            label.add_css_class("dim-label")
        elif ok:
            label.add_css_class("success")
        else:
            label.add_css_class("error")

    def _mark(self, key: str, ok: bool | None, detail: str) -> None:
        self._set_badge(self._status_labels[key], ok, detail)

    def _update_situation(self, env: eac_mod.EacEnvironment) -> None:
        state = env.setup_state
        if env.blocker:
            ok, text, subtitle = None, "Indisponível", env.blocker
        elif self._verified is True:
            ok = True
            text = "Configurado e verificado"
            subtitle = "O eac-status aprovou todos os testes."
        elif self._verified is False:
            ok = False
            text = "Reprovado na verificação"
            subtitle = (
                "O eac-status encontrou problemas. Use Reparar para corrigir "
                "sem refazer o que já está certo."
            )
        elif state == "configured":
            ok = True
            text = "Já configurado (aparentemente)"
            subtitle = (
                "Kernel e entrada/atalho do EAC encontrados. Use Verificar para "
                "confirmar; se algo estiver errado, use Reparar."
            )
        elif state == "incomplete":
            ok = False
            text = "Configuração incompleta"
            subtitle = (
                "Algumas partes do EAC existem, mas não todas. Use Reparar para "
                "concluir a configuração."
            )
        else:
            ok = None
            text = "Ainda não configurado"
            subtitle = "Use Configurar para executar o eac-setup."
        self._set_badge(self._situation_value, ok, text)
        self._situation_row.set_subtitle(escape_label(subtitle))
        self._next_step_row.set_subtitle(escape_label(env.firmware_hint))

    def _refresh_state(self) -> bool:
        env = eac_mod.detect_environment()
        self._env = env

        self._mark(
            "distro",
            env.cachyos,
            "CachyOS" if env.cachyos else "Outra distribuição",
        )
        self._mark("uefi", env.uefi, "Sim" if env.uefi else "Não")
        self._mark("tpm", env.tpm2, "Detectado" if env.tpm2 else "Ausente")
        self._mark(
            "iommu", env.iommu, "Habilitada" if env.iommu else "Desabilitada"
        )
        if env.secure_boot is None:
            self._mark("secure_boot", None, "Desconhecido")
        else:
            self._mark(
                "secure_boot",
                env.secure_boot,
                "Ativado" if env.secure_boot else "Desativado",
            )
        if env.setup_mode is None:
            self._mark("setup_mode", None, "Desconhecido")
        else:
            self._mark(
                "setup_mode",
                env.setup_mode,
                "Ativado" if env.setup_mode else "Desativado",
            )
        self._mark(
            "boot_manager",
            None if env.boot_manager not in eac_mod.MANAGER_LABELS else True,
            env.boot_manager_label,
        )
        self._mark(
            "kernel",
            env.kernel_installed,
            "Instalado" if env.kernel_installed else "Não instalado",
        )
        self._mark(
            "entry",
            env.firmware_entry,
            "Presente" if env.firmware_entry else "Ainda não configurada",
        )
        if self._verified is None:
            self._mark("verify", None, "Ainda não executada")
        elif self._verified:
            self._mark("verify", True, "Aprovada")
        else:
            self._mark("verify", False, "Reprovada — use Reparar")

        self._update_situation(env)
        self._warning_group.set_visible(bool(env.blocker))
        if env.blocker:
            self._warning_row.set_subtitle(escape_label(env.blocker))

        configured = env.setup_state in {"configured", "incomplete"}
        self._setup_button.set_label("Reparar" if configured else "Configurar")
        self._setup_button.set_sensitive(env.can_setup)
        self._boot_button.set_sensitive(env.can_setup and env.kernel_installed)
        self._status_button.set_sensitive(
            env.cachyos and env.status_available and not env.steam_deck
        )
        self._firmware_button.set_sensitive(env.uefi and not env.steam_deck)
        self._update_resume(env)
        return GLib.SOURCE_REMOVE

    # ─────────────────────────────── Retomar ───────────────────────────────

    def _update_resume(self, env: eac_mod.EacEnvironment) -> None:
        if eac_mod.read_resume() is None:
            self._resume_group.set_visible(False)
            return

        self._resume_group.set_visible(True)
        if env.blocker:
            self._resume_row.set_title("Ainda falta ajustar o firmware")
            self._resume_row.set_subtitle(
                escape_label(f"{env.blocker} Use “Abrir firmware” de novo.")
            )
            self._resume_continue.set_label("Abrir firmware")
        elif env.secure_boot is True:
            self._resume_row.set_title("Secure Boot já está ativado")
            self._resume_row.set_subtitle(
                "Rode a verificação para confirmar que a configuração está "
                "correta."
            )
            self._resume_continue.set_label("Verificar")
        else:
            self._resume_row.set_title("Você voltou do firmware (BIOS/UEFI)")
            self._resume_row.set_subtitle(
                "O próximo passo é rodar o eac-setup; ele corrige só o que "
                "estiver faltando."
            )
            self._resume_continue.set_label("Continuar")

    def _maybe_prompt_resume(self) -> bool:
        """Mostra o aviso de retomada uma vez por execução do app."""
        if self._resume_prompted or eac_mod.read_resume() is None:
            return GLib.SOURCE_REMOVE
        env = self._env
        if env is None:
            return GLib.SOURCE_REMOVE

        self._resume_prompted = True
        if env.blocker:
            body = (
                "Você reiniciou para o firmware, mas ainda falta um "
                f"requisito:\n\n{env.blocker}\n\n"
                "Use “Abrir firmware” de novo para terminar de ajustar a "
                "BIOS/UEFI."
            )
        elif env.secure_boot is True:
            body = (
                "O Secure Boot já aparece ativado no firmware.\n\n"
                "Deseja rodar a verificação (eac-status) agora para confirmar "
                "que a configuração está correta?"
            )
        else:
            body = (
                "Você reiniciou para o firmware. Se já salvou as alterações, "
                "o próximo passo é rodar o eac-setup — ele confere cada etapa "
                "e corrige só o que faltar.\n\nDeseja continuar agora?"
            )

        alert = Adw.AlertDialog.new("Você voltou do firmware (BIOS/UEFI)", body)
        alert.add_response("later", "Depois")
        alert.add_response("continue", "Continuar agora")
        alert.set_response_appearance(
            "continue", Adw.ResponseAppearance.SUGGESTED
        )
        alert.set_default_response("continue")
        alert.set_close_response("later")

        def _respond(dialog: Adw.AlertDialog, response: str) -> None:
            dialog.close()
            if response == "continue":
                self._on_resume_continue()

        alert.connect("response", _respond)
        alert.present(self.get_root())
        return GLib.SOURCE_REMOVE

    def _on_resume_continue(self, _button: Gtk.Button | None = None) -> None:
        env = self._env
        if env is None:
            GLib.idle_add(self._refresh_state)
            return
        if env.blocker:
            self._on_firmware(None)
        elif env.secure_boot is True:
            self._on_status(None)
        else:
            self._on_setup(None)

    def _on_resume_dismiss(self, _button: Gtk.Button) -> None:
        eac_mod.clear_resume()
        self._resume_group.set_visible(False)

    # ─────────────────────────────── Actions ───────────────────────────────

    def _confirm(self, title: str, body: str, label: str, callback) -> None:
        dialog = Adw.AlertDialog.new(title, body)
        dialog.add_response("cancel", "Cancelar")
        dialog.add_response("continue", label)
        dialog.set_response_appearance(
            "continue", Adw.ResponseAppearance.SUGGESTED
        )
        dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")

        def _respond(dialog: Adw.AlertDialog, response: str) -> None:
            dialog.close()
            if response == "continue":
                callback()

        dialog.connect("response", _respond)
        dialog.present(self.get_root())

    def _run_plan(
        self, plan, *, clear_verification: bool = False, keep_resume: bool = False
    ) -> None:
        view = ExecutionDialog(plan)

        def _done(ok: bool) -> None:
            if ok:
                if clear_verification:
                    # O eac-setup reexecutou todas as etapas; uma verificação
                    # anterior deixa de valer até rodar o eac-status de novo.
                    self._verified = None
                if not keep_resume:
                    eac_mod.clear_resume()
            GLib.idle_add(self._refresh_state)

        view.start(self.get_root(), on_complete=_done)

    def _on_setup(self, _button: Gtk.Button | None) -> None:
        manager = self._env.boot_manager if self._env is not None else None
        self._confirm(
            "Executar eac-setup?",
            _SETUP_WARNING,
            "Executar eac-setup",
            lambda: self._run_plan(
                eac_mod.setup_plan(manager), clear_verification=True
            ),
        )

    def _on_boot(self, _button: Gtk.Button | None) -> None:
        self._confirm(
            "Reiniciar no modo EAC?",
            _BOOT_WARNING,
            "Reiniciar",
            lambda: self._run_plan(eac_mod.boot_plan(), keep_resume=True),
        )

    def _on_status(self, _button: Gtk.Button | None) -> None:
        view = ExecutionDialog(eac_mod.status_plan())

        def _done(_ok: bool) -> None:
            verdict: bool | None = None
            if view.log_path is not None:
                try:
                    verdict = eac_mod.parse_status_log(
                        view.log_path.read_text(encoding="utf-8")
                    )
                except OSError:
                    verdict = None
            if verdict is None:
                # Cancelado, erro antes do veredito ou saída incompleta:
                # mantém o resultado anterior em vez de inventar um.
                verdict = self._verified
            self._verified = verdict
            if verdict is True:
                # Configuração aprovada: não há mais etapa pendente.
                eac_mod.clear_resume()
            GLib.idle_add(self._refresh_state)

        view.start(self.get_root(), on_complete=_done)

    def _on_firmware(self, _button: Gtk.Button | None) -> None:
        env = self._env
        steps = env.firmware_steps if env is not None else _FIRMWARE_FALLBACK

        def _go() -> None:
            # Antes de reiniciar, grava que existe uma etapa pendente. Ao
            # abrir o app de novo, a página avisa e oferece o próximo passo.
            eac_mod.write_resume()
            self._run_plan(eac_mod.firmware_plan(), keep_resume=True)

        self._confirm(
            "Reiniciar no firmware (BIOS/UEFI)?",
            _FIRMWARE_INTRO + steps + _FIRMWARE_RETURN,
            "Reiniciar agora",
            _go,
        )
