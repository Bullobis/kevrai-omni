# On-demand sidecar runtime

Kevrai Omni's default installer contains only Electron, the renderer and the
catalog. The Python sidecar (FastAPI backend + PyInstaller runtime, including
ffmpeg) is published as a release asset and installed on first launch.

## Versioning and reuse

- `package.json` → `kevraiSidecarRuntime` is the required runtime version.
- Installed runtimes live in
  `<userData>/runtimes/sidecar/<runtimeVersion>/<platform>-<arch>/`.
- App updates do not touch `userData`. If an updated app requires the same
  `kevraiSidecarRuntime`, the existing runtime is reused and **not downloaded
  again**.
- Bump `kevraiSidecarRuntime` only when the frozen sidecar or its dependencies
  change; the app fetches the new runtime once.

## Release assets

Each release publishes:

- `sidecar-manifest.json` — runtime version → platform/arch → file, size, sha256
- `sidecar-<runtimeVersion>-<platform>-<arch>.tar.gz` — frozen onedir tree

Supported keys: `win32-x64`, `linux-x64`, `darwin-x64`, `darwin-arm64`.

Download order: optional per-platform `urls` mirrors (for example a domestic
CDN link) → GitHub release → `gh-proxy.com` → `ghproxy.net`. Each mirror is
still verified against the same `size` and `sha256`. A custom mirror can be
forced with `KEVRAI_RUNTIME_FEED` (a base URL that serves
`sidecar-manifest.json` and the asset files). `KEVRAI_RUNTIME_REPO` overrides
the GitHub repository.

```json
{
  "runtimes": {
    "4.19.9": {
      "platforms": {
        "linux-x64": {
          "file": "sidecar-4.19.9-linux-x64.tar.gz",
          "urls": ["https://cdn.example.com/sidecar-4.19.9-linux-x64.tar.gz"],
          "sha256": "…",
          "size": 164963422
        }
      }
    }
  }
}
```

Prefer the stable Doubao short link (`https://aka.doubaocdn.com/s/...`): it
redirects to a freshly signed `byteimg.com` URL, so the short link itself has
no visible expiry parameter. Direct `p3-flow-sign.byteimg.com/...?x-expires=...`
links are temporary and should not be used as the only source. The client
allows redirects within `doubaocdn.com` and `byteimg.com` and still verifies
size/sha256 before installing.

### Injecting domestic mirrors into the release manifest

The release workflow reads [`runtime-mirrors.json`](../runtime-mirrors.json) and
writes matching URLs into each platform's `sidecar-manifest.json` entry:

```json
{
  "schema": 1,
  "runtimes": {
    "4.19.9": {
      "linux-x64": {
        "urls": ["https://aka.doubaocdn.com/s/..."],
        "sha256": "…",
        "size": 164963422,
        "canonical": true
      }
    }
  }
}
```

- `canonical: true` means the archive on the CDN is the canonical release
  asset: CI downloads it, verifies size/sha256, and publishes that exact file
  (so the manifest checksum and CDN link always match).
- Without `canonical`, CI builds a fresh archive and only attaches `urls` when
  their recorded size/sha256 match the freshly built file.
- Keys are `win32-x64`, `linux-x64`, `darwin-x64`, `darwin-arm64`; bump the
  runtime version key whenever `kevraiSidecarRuntime` changes.
- Windows/macOS runtime archives must be built on their own runners (or
  downloaded from a build-only CI run) before their Doubao links can be added.

## Local and offline testing

- Normal build: no frozen sidecar in the installer; first launch downloads it.
- Downloads support HTTP Range resume: partial archives live in
  `<userData>/runtimes/sidecar/.downloads/` and survive app restarts; failed
  mirrors retry twice before falling back, and the bootstrap page shows
  transferred size, MB/s and remaining time.
- `bash scripts/build_sidecar.sh` builds `python/dist/sidecar` and
  `scripts/build_linux.sh` packages it as
  `build/output/sidecar-<runtime>-linux-x64.tar.gz`.
- A full/offline installer can add the sidecar back as an `extraResources`
  entry (`from: python/dist/sidecar`, `to: sidecar`); the app prefers a bundled
  sidecar over the downloaded runtime.
