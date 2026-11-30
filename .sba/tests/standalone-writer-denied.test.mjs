import test from 'node:test';
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';

test('production and preview never dispatch a standalone guest writer', async () => {
    const source = (await readFile(new URL('../pages-middleware.mjs', import.meta.url), 'utf8'))
        .replace(/^import .*;$/gm, '');
    const { onRequest } = await import('data:text/javascript;base64,' + Buffer.from(source).toString('base64'));
    for (const [purpose, status] of [['production', 423], ['preview', 403]]) {
        const result = await onRequest({
            request: new Request('https://misub.invalid/api/sba/guest-sync', { method: 'POST' }),
            env: { SBA_PURPOSE: purpose },
            next: () => assert.fail('uncontrolled dispatch'),
        });
        assert.equal(result.status, status);
    }
});
