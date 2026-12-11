# DistroTune — pós-instalação e ajustes no Arch Linux e derivados

Coleção de scripts de pós-instalação do Arch Linux (e derivados como CachyOS)
migrada para uma interface gráfica em **Python + GTK4 + Libadwaita
(PyGObject)**. Tarefas privilegiadas usam **pkexec** (uma senha por lote); AUR,
AppImages e fixes rodam na sessão do usuário, com **askpass gráfico** quando o
sudo é necessário.

**Versão atual:** `v2.1.0`.

## Como usar

```bash
git clone https://github.com/rbgameslinux/distrotune.git
cd distrotune
chmod +x run.sh   # se baixou por ZIP em vez de git clone
./run.sh
```

`run.sh` recusa root, verifica `python3`, `python-gobject`, `gtk4`, `libadwaita`
e `polkit`. Se faltar algum, ele primeiro abre a janela de senha do **polkit**
via `pkexec`; sem `pkexec`, usa `sudo` **apenas se houver terminal**; sem os
dois, mostra o comando e sai:

```bash
sudo pacman -S --needed python python-gobject gtk4 libadwaita polkit
```

O app pode rodar direto da pasta do projeto ou ser instalado como aplicativo
do sistema.

### Instalar como aplicativo do sistema (Arch/CachyOS)

O diretório `packaging/` traz o PKGBUILD e um script que monta o pacote. O
pacote instala o programa em `/usr/lib/distrotune`, o comando `distrotune`, o
atalho no menu e o ícone:

```bash
./packaging/build.sh
sudo pacman -U dist/distrotune-2.1.0-1-any.pkg.tar.zst
```

Depois de instalar, procure por **DistroTune** no menu ou rode `distrotune`.
O comando antigo `arch-setup` continua funcionando como atalho por uma versão.
Para remover: `sudo pacman -R distrotune`.

Dependências: `python`, `python-gobject`, `gtk4`, `libadwaita` e `polkit`.
Opcionais: `cachyos-settings` (scripts do EAC-V2), `appstream` +
`archlinux-appstream-data` (catálogo da loja) e `paru`/`yay` (AUR).

### Atalho no menu rodando da pasta (opcional)

```bash
./scripts/install-desktop-entry.sh
```

Cria `~/.local/share/applications/io.github.rbgameslinux.DistroTune.desktop`
apontando para o `run.sh` desta pasta, com `Terminal=false`. Como é um `.desktop`
padrão XDG, o atalho aparece no menu do KDE, do XFCE/Thunar, do GNOME etc. Use
o atalho em vez de depender do duplo clique no `run.sh`: cada gerenciador de
arquivos trata `.sh` do seu jeito (o Thunar, por exemplo, pode abrir o arquivo
num editor). Se a pasta for movida ou apagada, o atalho deixa de funcionar.

## O que ele faz

- **Adicionar/Remover**: página de loja logo abaixo de Wallpapers, com três
  subitens. **Adicionar** mostra destaques e categorias do catálogo AppStream,
  com busca em repositórios oficiais e um switch AUR independente. **Remover**
  lista os aplicativos gráficos instalados em grade e desinstala com
  `pacman -Rns` após confirmação. **AppImages** reúne instalação, integração e
  remoção.
- **Pacotes**: base/opcionais em categorias, toggle AUR (paru/yay) e busca
  repo-first (AUR só quando habilitado).
- **AppImages**: Heroic, ZapZap, ProtonUp-Qt, Nexus, RecompLauncher e Epic com
  estrutura completa estilo Gear Lever — pasta `~/AppImages` (ou a configurada
  no GSettings), ícone em `.icons/`, `.desktop` com `DESKTOPINTEGRATION=1`,
  chaves `X-AppImage-*` e `gearlever.conf`. Dá para **arrastar um AppImage
  avulso** para a linha “Instalar AppImage avulso”. Sem o Gear Lever instalado
  também funciona; desligando o switch, volta a `~/.local/bin`. A aba também
  lista os AppImages já integrados e remove o arquivo, o atalho, os ícones e o
  registro do Gear Lever.
- **Serviços**: blocos para Virt-Manager, Samba e CUPS/Avahi.
- **Correções e wallpapers**: regra PipeWire para o microfone do ZapZap,
  wrapper do DaVinci Resolve com seleção de monitor via `niri` e download de
  wallpapers com barra de progresso.
- **EAC-V2 CachyOS**: automação do guia Easy Anti-Cheat Linux v2 usando os
  scripts oficiais `eac-setup`/`eac-status` do CachyOS. A página detecta se já
  existe configuração e mostra **já configurado**, **incompleto** ou **ainda
  não configurado**; exibe o estado de Secure Boot, TPM 2.0, IOMMU, kernel EAC
  e entrada de boot. O botão vira **Reparar** quando algo já existe, pois o
  `eac-setup` confere cada etapa e refaz só o que estiver faltando ou errado.
  O **Verificar** roda `eac-status` e grava o veredito na página. Também
  mostra **qual é o próximo passo no firmware**: o app não liga o Secure Boot
  sozinho, mas reinicia direto na BIOS/UEFI e orienta a ativação. Antes de
  reiniciar, grava um marcador local; ao abrir de novo, o app **já abre na
  página EAC** com o aviso “Você voltou do firmware” e o botão para continuar
  o processo (eac-setup ou verificação). Inclui reinício no modo EAC, tudo via
  `pkexec`, com confirmação antes das ações que mexem no boot.
- **Qualidade**: 142 testes automatizados; cada execução gera um log em
  `/tmp/distrotune-<data>-<hora>.log`.

### Loja completa (opcional)

A página Adicionar/Remover funciona sem dependências extras: sem o catálogo
AppStream ela cai para os arquivos `.desktop` instalados e para a busca do
`pacman`. Para nomes, descrições, categorias e ícones oficiais, instale:

```bash
sudo pacman -S --needed appstream archlinux-appstream-data libjxl
```

`libjxl` é usado para converter os ícones JXL do AppStream em PNG no cache. Se
ele não estiver presente, a loja usa o ícone do tema ou um ícone genérico.

## Licença

Copyright (C) 2026 rbgameslinux.

Este programa é software livre: você pode redistribuí-lo e/ou modificá-lo sob os
termos da **GNU General Public License versão 3**, publicada pela Free Software
Foundation. O texto completo está em [`LICENSE`](LICENSE).

A integração com o Gear Lever é uma **reimplementação independente do
comportamento/formato** (GSettings, `.desktop`, `.icons/`, `gearlever.conf`),
sem cópia de código-fonte do projeto Gear Lever, que também é GPL-3.0. Os
AppImages instalados e os wallpapers baixados mantêm as licenças dos seus
respectivos autores.
