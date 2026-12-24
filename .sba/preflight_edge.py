"""Re-use the pinned preflight compiler. Only edge.mjs is an upload target."""
import hashlib
import json
from pathlib import Path
import sys

from ech import build_bundle
from sources import inspect_checkout


def check_pipeline(root):
    pipeline = json.loads((root / '.sba/manifest.json').read_bytes())['pipeline']
    for key, name in [('lockDigest', 'requirements-linux.lock'), ('toolchainDigest', 'toolchain.py'),
                      ('argumentsDigest', 'ech.py')]:
        body = (root / '.sba' / name).read_bytes().replace(b'\r\n', b'\n')
        if pipeline[key] != hashlib.sha256(body).hexdigest():
            raise ValueError('EASYPROXY_SBA_BUILD_INPUT_DRIFT')


if __name__ == '__main__':
    output, sha = Path(sys.argv[1]), sys.argv[2]
    root = output / 'source'
    inspect_checkout(root, 'aiaimimi0920/EasyProxy', sha)
    check_pipeline(root)
    build_bundle(root, output / 'tools/esbuild/bin/esbuild', output / 'edge-build')
    inspect_checkout(root, 'aiaimimi0920/EasyProxy', sha)
