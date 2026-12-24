"""Check the actual runtime audit endpoints; never echo remote text, URLs or credentials."""
import json
import os
from pathlib import Path
from urllib.parse import urlsplit

import requests
import yaml


class InvalidManifest(RuntimeError):
    pass


def runtime_inputs(config, endpoints):
    if not endpoints:
        return config
    # Replace locations as a set, without copying production credentials or
    # exposing a workflow_dispatch URL parameter to the authenticated probe.
    urls = json.loads(endpoints)
    if not isinstance(urls, dict):
        raise InvalidManifest('RUNTIME_ENDPOINTS')
    original = (config.get('pool') or {}).get('detour_source_refs') or []
    refs = urls.pop('detour_source_refs', original)
    if (set(urls) != {'manifest', 'subscription', 'worker'} or not isinstance(refs, list)
            or not all(isinstance(ref, str) and ref.strip() and not ref.startswith('-') for ref in refs)):
        raise InvalidManifest('RUNTIME_ENDPOINTS')
    print(f'Runtime detour references: legacy={len(original)}, active={len(refs)}')
    for value in urls.values():
        url = urlsplit(value)
        if (url.scheme != 'https' or not url.hostname or url.username is not None or url.query or url.fragment
                or url.port not in (None, 443) or '\\' in value or any(c.isspace() for c in value)):
            raise InvalidManifest('RUNTIME_ENDPOINTS')
    return {'pool': {'detour_source_refs': refs},
            'subscriptions': [urls['subscription']],
            'source_sync': {'manifest_url': urls['manifest'], 'manifest_token': config['source_sync']['manifest_token'],
                            'fallback_subscriptions': [urls['subscription']]},
            'connectors': [{'input': urls['worker'], 'connector_config': {
                'access_token': config['connectors'][0]['connector_config']['access_token']}}]}


def verify(config, get=requests.get):
    sync = config['source_sync']
    url = urlsplit(sync['manifest_url'])
    token = sync['manifest_token']
    if (url.scheme != 'https' or not url.hostname or url.username is not None or url.query or url.fragment
            or url.path != '/api/manifest/aggregator-global' or not isinstance(token, str) or not token.strip()):
        raise InvalidManifest('MANIFEST_CONFIG')
    for profile, required in [('aggregator-global', {'proxy_uri', 'subscription'}),
                              ('easyproxies-ech-runtime', {'connector'})]:
        try:
            response = get(f'https://{url.netloc}/api/manifest/{profile}', timeout=15, allow_redirects=False,
                           headers={'Authorization': 'Bearer ' + token})
        except requests.RequestException:
            raise InvalidManifest(f'{profile} MANIFEST_UNREACHABLE') from None
        if response.status_code != 200:
            raise InvalidManifest(f'{profile} MANIFEST_HTTP_{response.status_code}')
        try:
            value = response.json()
            sources = value['sources']
            if (value['success'] is not True or value['profile']['customId'] != profile or not isinstance(sources, list)
                    or not any(row['kind'] in required and row.get('input') for row in sources)):
                raise InvalidManifest(f'{profile} MANIFEST_CONTENT')
        except (ValueError, KeyError, TypeError, AttributeError):
            raise InvalidManifest(f'{profile} MANIFEST_SCHEMA') from None
        print(f'{profile} verified: {len(sources)} sources')


if __name__ == '__main__':
    try:
        path = Path(os.environ['EASYPROXY_RUNTIME_CONFIG_PATH'])
        endpoints = os.environ.get('EASYPROXY_RUNTIME_ENDPOINTS')
        config = runtime_inputs(yaml.safe_load(path.read_text(encoding='utf-8-sig')), endpoints)
        verify(config)
        if endpoints:
            path.write_text(yaml.safe_dump(config), encoding='utf-8')
    except InvalidManifest as error:
        raise SystemExit(str(error)) from None
    except Exception:
        raise SystemExit('MANIFEST_CONFIG') from None
