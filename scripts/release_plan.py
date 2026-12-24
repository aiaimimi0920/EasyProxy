"""Read-only channel plan. Baselines are independently verified source commits, not tag order."""
import argparse
import json
import re
import subprocess
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
ALL = {'cloud', 'native', 'service', 'worker'}


def affected(path):
    if path.startswith(('tests/', '.sba/tests/', 'docs/records/')) or path in {'README.md', 'AGENTS.md'}:
        return set()
    if path.startswith('tools/easyproxyctl/'):
        return {'cloud', 'native'}
    if path == 'deploy/service/base/config.template.yaml':
        return {'native', 'service'}
    if path.startswith('deploy/upstreams/ech-workers/'):
        return {'worker'}
    if path.startswith(('docs/deployment.md', 'deploy/native/', 'scripts/lib/native_guide.py',
                        'scripts/package-native-', 'scripts/build-native-', 'scripts/render-github-release',
                        '.github/workflows/publish-github-release.')):
        return {'native'}
    if path.startswith('docs/') or path.endswith('.md') and path.startswith('.sba/'):
        return set()
    if path.startswith(('.sba/', 'upstreams/misub', 'upstreams/aggregator', 'workers/', '.github/workflows/sba-',
                        'scripts/refresh_misub_guest_pool', 'scripts/publish-aggregator-', 'scripts/materialize-aggregator-')):
        return {'cloud'}
    if path.startswith(('deploy/service/base/', 'scripts/easyproxy-import-code.py', 'scripts/check_runtime_manifest.py')):
        return {'service'}
    if path.startswith(('service/base/', 'scripts/easyproxy_source_audit', 'scripts/easyproxy_audit_')):
        return {'cloud', 'service', 'native'} if path.startswith('service/base/') else {'cloud', 'service'}
    if path.startswith('.github/workflows/publish-ghcr-images.'):
        return {'service', 'worker'}
    # Shared submodules, dependency contracts and unknown inputs require review on all channels.
    return ALL.copy()


def git(*args):
    return subprocess.check_output(['git', *args], cwd=ROOT).decode('utf-8')


def plan(bases, target, data_changed=False, native_tag=None, image_tag=None):
    if set(bases) != ALL or not all(re.fullmatch('[a-f0-9]{40}', sha) for sha in [*bases.values(), target]):
        raise ValueError('each channel requires a full source SHA')
    channels = {}
    for channel, base in bases.items():
        git('merge-base', '--is-ancestor', base, target)
        changes = git('diff', '--no-renames', '--name-only', '-z', base, target, '--').split('\0')
        paths = [path for path in changes if path and channel in affected(path)]
        channels[channel] = {'base': base, 'review': bool(paths), 'inputs': paths}
    service, worker = (channels[k]['review'] for k in ('service', 'worker'))
    ghcr = 'both' if service and worker else 'easyproxy' if service else 'ech-workers' if worker else None
    actions = {}
    for tag in (native_tag, image_tag):
        if tag is not None and not re.fullmatch(r'v[0-9]+\.[0-9]+\.[0-9]+', tag):
            raise ValueError('expected vMAJOR.MINOR.PATCH')
    if native_tag and channels['native']['review']:
        actions['publish-github-release.yml'] = {'release_tag': native_tag, 'draft': 'true'}
    if image_tag and ghcr:
        actions['publish-ghcr-images.yml'] = {'release_tag': image_tag, 'target': ghcr,
                                             'platforms': 'linux/amd64,linux/arm64'}
    return {'sourceSha': target, 'channels': channels, 'refreshData': data_changed,
            'ghcrTarget': ghcr, 'dispatchInputs': actions}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for name in sorted(ALL):
        parser.add_argument('--' + name, required=True, help='last accepted source SHA')
    parser.add_argument('--data-changed', action='store_true')
    parser.add_argument('--native-tag')
    parser.add_argument('--image-tag')
    options = vars(parser.parse_args())
    bases = {name: options.pop(name) for name in sorted(ALL)}
    print(json.dumps(plan(bases, git('rev-parse', 'HEAD').strip(), **options), indent=2))
