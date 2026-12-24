#!/usr/bin/env python3

from __future__ import annotations

import argparse
from pathlib import Path


def main() -> int:
    parser = argparse.ArgumentParser(description="Render a GitHub release body for EasyProxy.")
    parser.add_argument("--tag", required=True)
    parser.add_argument("--owner", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--service-image-name", default="easy-proxy-monorepo-service")
    parser.add_argument("--worker-image-name", default="ech-workers-monorepo")
    args = parser.parse_args()

    body = f"""# EasyProxy {args.tag}

## Summary

This is the native EasyProxy and `easyproxyctl` release. It does not upgrade
installed gateways, change SpringBok's active cloud release, or publish subscriptions.
Use the matching GHCR workflow result to check image availability and validation.

## Native Packages

- `easyproxy-linux-amd64.tar.gz`
- `easyproxy-linux-arm64.tar.gz`
- `easyproxy-windows-amd64.zip`
- matching `easyproxyctl-*` archives
- `config.example.yaml`, `easyproxy.service`, and both Linux/Windows installers
- `native-install-update.md`
- `SHA256SUMS` and `release-manifest.json`

Windows arm64 is not supported. Verify the SHA256 checksum and GitHub build
provenance attestation before installation. Existing config and SQLite state
are preserved unless explicit config replacement or data rollback is requested.
The attestation is published through GitHub's artifact-attestations service;
verify it from the release repository rather than expecting a detached signature file.

## GHCR targets (published separately)

- `ghcr.io/{args.owner}/{args.service_image_name}:{args.tag}`
- `ghcr.io/{args.owner}/{args.worker_image_name}:{args.tag}`

Use endpoints and credentials from your own installation, not another operator's release.

## Config Distribution

The `service/base` image can bootstrap from:

- `EASY_PROXY_IMPORT_CODE`
- `/etc/easyproxy/bootstrap/r2-bootstrap.json`

See:

- `docs/deployment.md#service-base-config-distribution`
- `docs/release.md#release-checklist`

## Validation Baseline

The repository validation workflow remains:

- `Validate`

For a full release, confirm the latest successful runs of:

- `Validate`
- `Publish GHCR Images`
"""

    output_path = Path(args.output)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(body.rstrip() + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
