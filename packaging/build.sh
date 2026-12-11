#!/usr/bin/env bash
# Monta o pacote Arch/CachyOS do DistroTune em dist/.
# Uso: ./packaging/build.sh

set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$DIR/.." && pwd)"
OUT="${OUT_DIR:-$ROOT/dist}"

app_version="$(sed -n 's/^APP_VERSION = "\(.*\)"$/\1/p' "$ROOT/distrotune/__init__.py")"
pkg_version="$(sed -n 's/^pkgver=//p' "$DIR/PKGBUILD")"
expected="${app_version//-/}"

if [ "$pkg_version" != "$expected" ]; then
    echo "[ERRO] pkgver ($pkg_version) difere de APP_VERSION ($app_version -> $expected)." >&2
    echo "[DICA] Atualize packaging/PKGBUILD ao subir a versão." >&2
    exit 1
fi

if ! command -v makepkg >/dev/null 2>&1; then
    echo "[ERRO] makepkg não encontrado. Instale o grupo base-devel." >&2
    exit 1
fi

if [ "$(id -u)" -eq 0 ]; then
    echo "[ERRO] Não rode este script como root; o makepkg recusa root." >&2
    exit 1
fi

work="$(mktemp -d "${TMPDIR:-/tmp}/distrotune-pkg.XXXXXX")"
trap 'rm -rf "$work"' EXIT

mkdir -p "$work/src" "$OUT"

# Copia apenas o que entra no pacote e nos testes (sem .git, logs ou caches).
cp -a "$ROOT/distrotune" "$ROOT/tests" "$ROOT/scripts" "$ROOT/LICENSE" \
   "$ROOT/README.md" "$ROOT/run.sh" "$ROOT/.gitignore" "$work/src/"
cp -a "$DIR" "$work/src/packaging"
cp "$DIR/PKGBUILD" "$DIR/distrotune-launcher" \
   "$DIR/io.github.rbgameslinux.DistroTune.desktop" \
   "$DIR/io.github.rbgameslinux.DistroTune.svg" \
   "$work/src/"
find "$work/src" -type d -name '__pycache__' -prune -exec rm -rf {} +
find "$work/src" -type f \( -name '*.pyc' -o -name '*.pyo' \) -delete

echo "[INFO] Montando $pkg_version em $work/src ..."
(cd "$work/src" && makepkg -f --noconfirm --cleanbuild)

shopt -s nullglob
packages=("$work"/src/*.pkg.tar.zst)
if [ "${#packages[@]}" -eq 0 ]; then
    echo "[ERRO] Nenhum pacote foi gerado." >&2
    exit 1
fi

for package in "${packages[@]}"; do
    install -m644 "$package" "$OUT/"
done

echo
echo "[OK] Pacote gerado em $OUT:"
ls -1 "$OUT"/*.pkg.tar.zst
echo
echo "Para instalar:"
echo "  sudo pacman -U $OUT/$(basename "${packages[0]}")"
