#!/usr/bin/env bash
# Kevrai Omni — Linux installers (AppImage + .deb). Run on Linux.
#
# Output:
#   build/output/Kevrai-Omni-<version>-x86_64.AppImage
#   build/output/Kevrai-Omni-<version>-amd64.deb
#
# The artifact base name must stay in sync with `artifactName` in
# electron-builder.yml (Kevrai-Omni-${version}-${arch}.${ext}); it is
# deliberately spaceless so GitHub release URLs match latest*.yml.
#
# Requires: node, npm, dpkg-deb (for verifying .deb), squashfs (for AppImage).

set -euo pipefail
cd "$(dirname "$0")/.."

INDEX="${KEVRAI_PIP_INDEX:-https://mirrors.tencent.com/pypi/simple/}"
VERSION="$(node -p "require('./package.json').version" 2>/dev/null || echo 2.8.1)"
APPIMAGE="build/output/Kevrai-Omni-${VERSION}-x86_64.AppImage"
DEB="build/output/Kevrai-Omni-${VERSION}-amd64.deb"

step() { printf "\n\033[36m==>\033[0m %s\n" "$1"; }
fail() { printf "\n\033[31m==>\033[0m %s\n" "$1" >&2; exit 1; }

step "0. Tooling check"
command -v node >/dev/null 2>&1 || fail "node not on PATH"
command -v npm >/dev/null 2>&1  || fail "npm not on PATH"
command -v python >/dev/null 2>&1 || command -v python3 >/dev/null 2>&1 \
  || fail "python / python3 not on PATH"
echo "  node: $(node -v)  npm: $(npm -v)"

step "1. npm install (verified)"
npm config set registry https://registry.npmmirror.com 2>/dev/null || true
export ELECTRON_MIRROR="${ELECTRON_MIRROR:-https://registry.npmmirror.com/-/binary/electron/}"
if [ -f package-lock.json ]; then
  npm ci --no-audit --no-fund 2>&1 | tail -5 || fail "npm ci failed"
else
  npm install --no-audit --no-fund 2>&1 | tail -5 || fail "npm install failed"
fi
[ -d node_modules/electron ] || fail "node_modules/electron missing"

step "2. python -m pip install -r requirements.txt"
PY="$(command -v python || command -v python3)"
${PY} -m pip install -i "${INDEX}" --disable-pip-version-check \
  -r python/requirements.txt || fail "pip install failed"

step "3. Verify frozen sidecar"
# electron-builder packs python/dist/sidecar as extraResources. A bundle
# missing pip-runner installs fine but every engine/env install is broken at
# runtime (pip falls back to re-launching the sidecar and hits port 17890).
# Validate BEFORE deleting old artifacts: a failed check must not destroy the
# last known-good installers.
[ -x python/dist/sidecar/sidecar ] || fail "python/dist/sidecar/sidecar missing; run scripts/build_sidecar.sh first"
[ -x python/dist/sidecar/pip-runner ] || fail "python/dist/sidecar/pip-runner missing; rebuild with scripts/build_sidecar.sh"

step "4. Clean prior artifacts"
# build/output is shared with build_windows.sh (electron-builder.yml hardcodes
# `directories.output`).  The Windows script no longer wipes it wholesale so the
# two can run in either order without destroying each other's output; this one
# still does, which is the asymmetry to be aware of when running them back to
# back.  To keep both platforms' artifacts, build them into separate checkouts
# or move the outputs aside between runs.
rm -rf build/output dist

step "5. electron-builder --linux AppImage deb"
export ELECTRON_BUILDER_BINARIES_MIRROR="${ELECTRON_BUILDER_BINARIES_MIRROR:-https://registry.npmmirror.com/-/binary/electron-builder-binaries/}"
export CSC_IDENTITY_AUTO_DISCOVERY=false
npx --yes electron-builder --linux AppImage deb --x64 --publish never \
  --config.npmRebuild=false \
  --config.extraMetadata.main="electron/main.js" \
  || fail "electron-builder failed"

step "6. Verify outputs"
[ -f "${APPIMAGE}" ] || fail "AppImage missing at ${APPIMAGE}"
[ -f "${DEB}" ]      || fail ".deb missing at ${DEB}"

for f in "${APPIMAGE}" "${DEB}"; do
  SIZE_BYTES="$(stat -c %s "$f")"
  SIZE_MB="$(awk -v b="${SIZE_BYTES}" 'BEGIN { printf "%.1f", b/1024/1024 }')"
  SHA256="$(sha256sum "$f" | awk '{print $1}')"
  echo "  $(basename "$f")  ${SIZE_MB} MiB  ${SHA256}"
done

echo ""
echo "✅ Linux installers built"
echo "   ${APPIMAGE}"
echo "   ${DEB}"