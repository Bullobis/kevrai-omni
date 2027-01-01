#!/usr/bin/env bash
# Kevrai Omni — release runbook.
#
# Pre-flight checks (all must pass):
#   * `gh` CLI installed and authenticated
#   * `GITHUB_TOKEN` env var set; NEW (rotated) PAT, not the leaked one
#   * PAT prefix is `ghp_` or `github_pat_` and is ≥ 40 chars
#   * The destination tag (default v$VERSION) does NOT already exist
#   * Both Windows + Linux artifacts are built and present in build/output
#   * Working tree is clean (no uncommitted changes)
#
# Flags:
#   --dry-run    Print every action we'd take, but don't actually release.
#   --skip-build Skip `build_windows.sh` / `electron-builder --linux`.

set -euo pipefail
cd "$(dirname "$0")/.."

INDEX="${KEVRAI_PIP_INDEX:-https://mirrors.tencent.com/pypi/simple/}"
VERSION="$(node -p "require('./package.json').version" 2>/dev/null || echo 1.0.0)"
REPO="${REPO:-Bullobis/kevrai-omni}"
TAG="${TAG:-v${VERSION}}"

DRY_RUN=0
SKIP_BUILD=0
for arg in "$@"; do
  case "${arg}" in
    --dry-run)    DRY_RUN=1 ;;
    --skip-build) SKIP_BUILD=1 ;;
    --repo=*)     REPO="${arg#--repo=}" ;;
    --version=*)  VERSION="${arg#--version=}" ;;
    --tag=*)      TAG="${arg#--tag=}" ;;
    -h|--help)
      sed -n '2,30p' "$0"
      exit 0
      ;;
    *) echo "unknown flag: $arg" >&2; exit 2 ;;
  esac
done

step() { printf "\n\033[36m==>\033[0m %s\n" "$1"; }
fail() { printf "\n\033[31m==>\033[0m %s\n" "$1" >&2; exit 1; }
info() { printf "  %s\n" "$1"; }

# ----------------------------------------------------------------------
step "0a. Official release path"
# ----------------------------------------------------------------------
# Since the sidecar runtime is downloaded on first launch, a valid release
# must include sidecar-manifest.json plus runtime tarballs for win32-x64,
# linux-x64, darwin-x64 and darwin-arm64.  This local script can only build
# the host platform, so uploading its output would leave fresh installs on
# other platforms unable to bootstrap.  Use the GitHub Actions release
# workflow (tag push) instead.
if [ "${KEVRAI_LEGACY_LOCAL_RELEASE:-0}" != "1" ]; then
  fail "本地 release.sh 不再用于正式发布：请推送版本 tag（例如 v4.20.0）触发 .github/workflows/release.yml，由 CI 构建四平台 runtime、sidecar-manifest.json 和安装包。仅调试旧流程时设置 KEVRAI_LEGACY_LOCAL_RELEASE=1。"
fi

# ----------------------------------------------------------------------
step "0. Pre-flight: required env"
# ----------------------------------------------------------------------
: "${GITHUB_TOKEN:?Set GITHUB_TOKEN (rotate the old one first!)}"
command -v gh >/dev/null 2>&1 || fail "gh CLI not installed"

# ----------------------------------------------------------------------
step "1. Reject the leaked token (belt-and-suspenders)"
# ----------------------------------------------------------------------
LEAKED_PREFIX="ghp_xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx"
if [[ "${GITHUB_TOKEN}" == "${LEAKED_PREFIX}"* ]]; then
  fail "You are using the token that was pasted in chat. Rotate it first."
fi

# New PAT must look like a real GitHub PAT
case "${GITHUB_TOKEN}" in
  ghp_*)            : ;;
  github_pat_*)     : ;;
  *) fail "GITHUB_TOKEN must start with 'ghp_' or 'github_pat_' (current prefix: ${GITHUB_TOKEN:0:8}…)" ;;
esac
if [ "${#GITHUB_TOKEN}" -lt 40 ]; then
  fail "GITHUB_TOKEN looks too short (${#GITHUB_TOKEN} chars, need ≥ 40)"
fi
info "token shape OK (prefix matches, ≥ 40 chars)"

# ----------------------------------------------------------------------
step "2. Verify gh auth status with the new token"
# ----------------------------------------------------------------------
if [ "${DRY_RUN}" -eq 1 ]; then
  echo "  (dry-run) skipping gh auth status"
else
  GH_TOKEN="${GITHUB_TOKEN}" gh auth status || fail "gh is not authenticated with the supplied token"
fi

# ----------------------------------------------------------------------
step "3. Tag ${TAG} must NOT already exist on ${REPO}"
# ----------------------------------------------------------------------
if [ "${DRY_RUN}" -eq 1 ]; then
  echo "  (dry-run) skipping tag existence check"
else
  if GH_TOKEN="${GITHUB_TOKEN}" gh release view "${TAG}" --repo "${REPO}" >/dev/null 2>&1; then
    fail "tag ${TAG} already exists on ${REPO}; bump version or pick a new TAG"
  fi
  info "tag ${TAG} is free"
fi

# ----------------------------------------------------------------------
step "4. Working tree must be clean"
# ----------------------------------------------------------------------
if git rev-parse --git-dir >/dev/null 2>&1; then
  if [ -n "$(git status --porcelain 2>/dev/null)" ]; then
    # The runbook lists a clean tree as a pre-flight requirement, so a dirty
    # one has to stop the release: building here would ship uncommitted code
    # that no tag describes. --dry-run still reports it and continues.
    if [ "${DRY_RUN}" -eq 1 ]; then
      info "warning: working tree has uncommitted changes (dry-run continues)"
      git status --porcelain | head -10
    else
      git status --porcelain | head -10
      fail "working tree has uncommitted changes; commit or stash them first"
    fi
  else
    info "working tree clean"
  fi
else
  info "(no git repo)"
fi

# ----------------------------------------------------------------------
step "5. Build installers"
# ----------------------------------------------------------------------
if [ "${SKIP_BUILD}" -eq 1 ]; then
  info "skip-build requested; assuming build/output already populated"
else
  # Build the frozen PyInstaller sidecar FIRST so electron-builder packs it
  # (electron-builder.yml extraResources -> python/dist/sidecar). Optional:
  # if the sidecar build deps cannot be installed (offline) we fall back to
  # bundling the source sidecar, which still runs when a Python 3.10+ exists.
  export KEVRAI_SIDECAR_OPTIONAL=1
  bash scripts/build_sidecar.sh || fail "build_sidecar.sh failed"
  bash scripts/build_windows.sh || fail "build_windows.sh failed"
  # Align with scripts/build_linux.sh: never auto-publish (gh release create
  # below handles upload), disable code-sign auto-discovery, skip native
  # rebuild, and pin the electron entry point.  --publish never is REQUIRED:
  # without it electron-builder tries to upload assets to GitHub directly and
  # races / double-uploads against our explicit `gh release create`.
  export CSC_IDENTITY_AUTO_DISCOVERY=false
  export ELECTRON_BUILDER_BINARIES_MIRROR="${ELECTRON_BUILDER_BINARIES_MIRROR:-https://registry.npmmirror.com/-/binary/electron-builder-binaries/}"
  npx --yes electron-builder --linux --publish never \
    --config.npmRebuild=false \
    --config.extraMetadata.main="electron/main.js" \
    || fail "electron-builder --linux failed (try again or use --skip-build)"
fi

# ----------------------------------------------------------------------
step "6. Collect artifacts"
# ----------------------------------------------------------------------
shopt -s nullglob
# Installers + portable archives + auto-update metadata (latest*.yml) +
# differential-update blockmaps. latest.yml / latest-linux.yml are REQUIRED
# for electron-updater to discover and verify updates.
ARTIFACTS=(
  build/output/*.exe
  build/output/*.zip
  build/output/*.AppImage
  build/output/*.deb
  build/output/*.dmg
  build/output/latest*.yml
  build/output/*.blockmap
)
if [ "${#ARTIFACTS[@]}" -eq 0 ]; then
  fail "no artifacts found in build/output/"
fi
info "artifacts:"
for a in "${ARTIFACTS[@]}"; do
  size=$(stat -c %s "$a" 2>/dev/null || stat -f %z "$a")
  printf "    %s (%s bytes)\n" "$a" "$size"
done

# ----------------------------------------------------------------------
step "6b. Generate SHA256SUMS.txt for distributables"
# ----------------------------------------------------------------------
# Users verify installers out-of-band.  Auto-update metadata (latest*.yml +
# blockmap) already carries electron-updater's own sha512, so this manifest
# covers only the user-downloadable installers/archives.  Generated with the
# standard `sha256sum` (fallback `shasum -a 256` on macOS) so the file is
# directly verifiable with `sha256sum -c SHA256SUMS.txt`.
SUMS_FILE="build/output/SHA256SUMS.txt"
SUMS_ARTIFACTS=(
  build/output/*.exe
  build/output/*.zip
  build/output/*.AppImage
  build/output/*.deb
  build/output/*.dmg
)
if [ "${#SUMS_ARTIFACTS[@]}" -eq 0 ]; then
  fail "no distributable installers found to checksum"
fi
(
  cd build/output
  if command -v sha256sum >/dev/null 2>&1; then
    sha256sum "${SUMS_ARTIFACTS[@]#build/output/}" > SHA256SUMS.txt
  else
    shasum -a 256 "${SUMS_ARTIFACTS[@]#build/output/}" > SHA256SUMS.txt
  fi
)
info "SHA256SUMS.txt:"
sed 's/^/    /' "${SUMS_FILE}"
# Upload the checksum manifest alongside the installers.
ARTIFACTS+=("${SUMS_FILE}")

# ----------------------------------------------------------------------
step "7. Generate release notes"
# ----------------------------------------------------------------------
NOTES_FILE="build/output/RELEASE_NOTES.md"
mkdir -p "$(dirname "${NOTES_FILE}")"
# Prefer the project's curated release notes for this version; fall back to a
# generic generated note so the script never ships empty release text.
PROJECT_NOTES="RELEASE_NOTES_${VERSION}.md"
if [ -f "${PROJECT_NOTES}" ]; then
  cp "${PROJECT_NOTES}" "${NOTES_FILE}"
  info "using ${PROJECT_NOTES} as release notes"
else
  cat > "${NOTES_FILE}" <<EOF
# Kevrai Omni ${VERSION}

Windows: installer (\`Kevrai-Omni-${VERSION}-x64.exe\`) + portable zip
(\`Kevrai-Omni-${VERSION}-x64.zip\`). Linux: AppImage + deb.
Auto-update metadata (\`latest.yml\` / \`latest-linux.yml\`) is included so
the in-app updater can discover and verify this release.

## Highlights
- Model market: 120+ curated open models (LLM / TTS / Image / Video / 3D / Audio / SR).
- Engine market: on-demand downloads (llama.cpp, MNN, ONNX Runtime, vLLM, …).
- Kevrai Agent: pluggable skill packs + short-drama studio.
- In-app auto-update (electron-updater, GitHub releases).
- Lazy installer: the installer itself is small; engines/models download on first use.

## Quick start
1. Windows: run \`Kevrai-Omni-${VERSION}-x64.exe\` (installer) or unzip
   \`Kevrai-Omni-${VERSION}-x64.zip\` (portable).
2. Launch from desktop shortcut (installer) or the unzipped folder (portable).
3. Open "AI 引擎" tab → install \`llama.cpp\` (first time).
4. Open "模型市场" → pick a model → download, or use GGUF 全量化.

## Verify downloads (optional but recommended)
A \`SHA256SUMS.txt\` is attached to this release. After downloading an
installer, verify its integrity from the same folder:
\`\`\`bash
sha256sum -c SHA256SUMS.txt --ignore-missing
\`\`\`
On Windows, compare the printed SHA256 in \`SHA256SUMS.txt\` against
\`Get-FileHash .\\Kevrai-Omni-${VERSION}-x64.exe -Algorithm SHA256\`.
EOF
  info "generated fallback release notes (${PROJECT_NOTES} not found)"
fi
info "release notes: ${NOTES_FILE}"

# ----------------------------------------------------------------------
step "8. ${DRY_RUN:+dry-run }Create the release"
# ----------------------------------------------------------------------
if [ "${DRY_RUN}" -eq 1 ]; then
  echo "  (dry-run) would run:"
  echo "    gh release create ${TAG} \\"
  for a in "${ARTIFACTS[@]}"; do
    echo "      ${a} \\"
  done
  echo "      --repo ${REPO} \\"
  echo "      --title 'Kevrai Omni ${VERSION}' \\"
  echo "      --notes-file ${NOTES_FILE}"
  echo ""
  echo "✅ Dry-run complete. No release was created."
  exit 0
fi

GH_TOKEN="${GITHUB_TOKEN}" gh release create "${TAG}" \
  "${ARTIFACTS[@]}" \
  --repo "${REPO}" \
  --title "Kevrai Omni ${VERSION}" \
  --notes-file "${NOTES_FILE}" \
  || fail "gh release create failed"

echo ""
echo "✅ Release ${TAG} published to ${REPO}"
echo "   verify: gh release view ${TAG} --repo ${REPO}"
echo "   sha / size of one artifact:"
SAMPLE="${ARTIFACTS[0]}"
sha256sum "${SAMPLE}" 2>/dev/null || shasum -a 256 "${SAMPLE}"
