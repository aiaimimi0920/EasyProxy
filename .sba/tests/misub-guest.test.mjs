import test from 'node:test';
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { mkdtemp } from 'node:fs/promises';
import path from 'node:path';
import { createRuntime } from './miniflare-runtime.mjs';

const code = (await readFile(new URL('../misub-managed.mjs', import.meta.url), 'utf8'))
    .replace("import { authMiddleware } from './modules/auth-middleware.js';",
        'const authMiddleware = async request => request.headers.get("Cookie") === "fixture-auth";')
    .replace("import { invalidateD1CollectionCache } from './storage-adapter.js';",
        'const invalidateD1CollectionCache = () => {};')
    .replace("'../src/shared/backup-format.js'",
        JSON.stringify(new URL('../../upstreams/misub/src/shared/backup-format.js', import.meta.url).href))
    .replace("'./sba-body.mjs'",
        JSON.stringify(new URL('../misub-body.mjs', import.meta.url).href));

const { guestSync, managedSync } = await import('data:text/javascript;base64,' + Buffer.from(code).toString('base64'));

test('real D1: 519 managed rows and profile commit together, including stale and rollback cases', {
    skip: !process.env.EASYPROXY_TEST_MINIFLARE || !process.env.EASYPROXY_TEST_ARTIFACT_ROOT,
}, async t => {
    const root = await mkdtemp(path.join(process.env.EASYPROXY_TEST_ARTIFACT_ROOT, 'sync-batch-'));
    const mf = await createRuntime(process.env.EASYPROXY_TEST_MINIFLARE, {
        modules: true, script: 'export default {fetch(){return new Response()}}',
        compatibilityDate: '2026-03-25', d1Databases: ['MISUB_DB'],
    }, root);
    t.after(() => mf.dispose());
    const db = await mf.getD1Database('MISUB_DB');
    await db.prepare('CREATE TABLE subscriptions(id TEXT PRIMARY KEY, data TEXT, updated_at TEXT)').run();
    await db.prepare("CREATE TABLE profiles(id TEXT PRIMARY KEY, data TEXT CHECK(data NOT LIKE '%reject-test%'), updated_at TEXT)").run();
    const sha = 'b'.repeat(40);
    const rows = Array.from({ length: 519 }, (_, i) => ({ id: `proxy_runtime_node_${i + 1}`, kind: 'proxy_uri',
        input: 'trojan://fixture@192.0.2.1:443#' + i, url: 'trojan://fixture@192.0.2.1:443#' + i, enabled: true, notes: 'a'.repeat(1024) }));
    const profile = { id: 'aggregator_global', customId: 'aggregator-global', subscriptions: [], enabled: true,
        manualNodes: rows.map(r => r.id) };
    async function send(before, subscriptions, profiles, binding = db) {
        const request = new Request('https://fixture.invalid/api/sba/managed-sync', { method: 'POST',
            headers: { Origin: 'https://fixture.invalid', Cookie: 'fixture-auth' },
            body: JSON.stringify({ before, sourceSha: sha, operationId: 'a'.repeat(32), diff: { subscriptions, profiles } }) });
        return (await managedSync({ request, env: { MISUB_DB: binding, SBA_RELEASE_SHA: sha } })).status;
    }
    const add = added => ({ added, updated: [], removed: [] });
    const update = updated => ({ added: [], updated, removed: [] });
    assert.equal(await send({ subscriptions: [], profiles: [] }, add(rows), add([profile])), 200);
    const before = { subscriptions: rows, profiles: [profile] };
    const next = update(rows.map(row => ({ ...row, notes: 'new' })));
    assert.equal(await send(before, next, update([{ ...profile, name: 'reject-test' }])), 503);
    assert.equal(await db.prepare(`SELECT count(*) AS n FROM subscriptions WHERE data LIKE '%new%'`).first('n'), 0);
    assert.equal(await send(before, next, update([profile])), 200);
    assert.equal(await send(before, next, update([profile])), 409);
    const race = { prepare: sql => db.prepare(sql), batch: async statements => {
        await db.prepare(`UPDATE subscriptions SET data = '{}' WHERE id = 'proxy_runtime_node_519'`).run();
        return db.batch(statements);
    } };
    assert.equal(await send({ subscriptions: next.updated, profiles: [profile] }, update(rows), update([profile]), race), 503);
    assert.equal(await db.prepare(`SELECT count(*) AS n FROM subscriptions WHERE data LIKE '%new%'`).first('n'), 518);
});

test('deployed middleware dispatches guest-sync in production and isolates it in preview', async () => {
    const source = (await readFile(new URL('../pages-middleware.mjs', import.meta.url), 'utf8'))
        .replace(
            "import { managedSync, guestSync } from './sba-managed.js';",
            "const managedSync = async () => new Response('managed'); const guestSync = async () => Response.json({ success: true, code: 'GUEST_DISPATCHED' }, { status: 200 });",
        )
        .replace(
            "import { quotaStatus, filterQuotaManifest } from './sba-quota.mjs';",
            "const quotaStatus = async () => new Response('quota'); const filterQuotaManifest = async () => new Response('manifest');",
        );
    const { onRequest } = await import('data:text/javascript;base64,' + Buffer.from(source).toString('base64'));
    const prod = await onRequest({
        request: new Request('https://misub.invalid/api/sba/guest-sync', { method: 'POST' }),
        env: { SBA_PURPOSE: 'production' },
        next: () => assert.fail('unexpected fallback dispatch'),
    });
    assert.equal(prod.status, 200);
    assert.deepEqual(await prod.json(), { success: true, code: 'GUEST_DISPATCHED' });

    const prev = await onRequest({
        request: new Request('https://misub.invalid/api/sba/guest-sync', { method: 'POST' }),
        env: { SBA_PURPOSE: 'preview' },
        next: () => assert.fail('unexpected fallback dispatch'),
    });
    assert.equal(prev.status, 403);
});

function createMemoryEnv(initialSubscriptions, initialProfiles, sha = 'a'.repeat(40)) {
    const db = {
        subscriptions: new Map(initialSubscriptions.map(row => [row.id, structuredClone(row)])),
        profiles: new Map(initialProfiles.map(row => [row.id, structuredClone(row)])),
    };
    return {
        db,
        env: {
            SBA_RELEASE_SHA: sha,
            MISUB_DB: {
                prepare(sql) {
                    const table = sql.includes('subscriptions') ? 'subscriptions' : 'profiles';
                    return {
                        bind: (...args) => ({ sql, table, args }),
                        all: async () => ({
                            success: true,
                            results: [...db[table].values()].map(row => ({ id: row.id, data: JSON.stringify(row) })),
                        }),
                    };
                },
                async batch(statements) {
                    return statements.map(({ sql, table, args }) => {
                        if (sql.startsWith('INSERT')) for (let i = 0; i < args.length; i += 2) db[table].set(args[i], JSON.parse(args[i + 1]));
                        if (sql.startsWith('DELETE')) for (const id of args) db[table].delete(id);
                        return { success: true };
                    });
                },
            },
        },
    };
}

function guestRow(index, uri) {
    return {
        id: `proxy_guest_node_${index}`,
        kind: 'proxy_uri',
        name: `UR-Guest-${index}`,
        enabled: true,
        group: 'Managed Guest Proxies',
        notes: 'Verified by EasyProxy guest audit.',
        input: uri,
        url: uri,
        probe_status: 'verified',
        detected_kind: 'proxy_uri',
        last_probe_at: 'guest-audit-run-1',
        probe_message: 'Verified by shared EasyProxy runtime audit.',
        probe_input: uri,
        options: { managed_by: 'easyproxy_guest_sources', source_role: 'guest_effective_proxy', sync_managed: true },
    };
}

test('guestSync adds HTTP+TLS and WireGuard guest nodes while preserving agg runtime nodes and ECH/ZenProxy connectors', async () => {
    const aggNode = { id: 'proxy_runtime_node_1', kind: 'proxy_uri', enabled: true, input: 'trojan://agg@192.0.2.1:443#agg', url: 'trojan://agg@192.0.2.1:443#agg' };
    const echConn = { id: 'conn_ech_workers_pref_1', kind: 'connector', enabled: true, input: 'https://edge.example.workers.dev', url: 'https://edge.example.workers.dev' };
    const zenConn = { id: 'conn_zenproxy_primary', kind: 'connector', enabled: true, input: 'https://zen.example.com', url: 'https://zen.example.com' };
    const baseProfile = {
        id: 'aggregator_global',
        customId: 'aggregator-global',
        name: 'Aggregator Global',
        enabled: true,
        isPublic: false,
        expiresAt: '',
        subscriptions: [],
        manualNodes: [aggNode.id, echConn.id, zenConn.id],
    };
    const { db, env } = createMemoryEnv([aggNode, echConn, zenConn], [baseProfile]);

    const g1 = guestRow(1, 'http://tok1@proxy.ur.example:443?security=tls&sni=proxy.ur.example#UR-STD-US-1');
    const g2 = guestRow(2, 'wireguard://privKey@198.51.100.9:51820?address=10.66.0.2%2F32&publickey=pubKey#UR-WG-DE-1');
    const updatedProfile = {
        ...baseProfile,
        manualNodes: [aggNode.id, g1.id, g2.id, echConn.id, zenConn.id],
    };

    const res = await guestSync({
        env,
        request: new Request('https://misub.invalid/api/sba/guest-sync', {
            method: 'POST',
            headers: { Origin: 'https://misub.invalid', Cookie: 'fixture-auth', 'Content-Type': 'application/json' },
            body: JSON.stringify({
                operationId: '1'.repeat(32),
                sourceSha: 'a'.repeat(40),
                before: { subscriptions: [aggNode, echConn, zenConn], profiles: [baseProfile] },
                diff: {
                    subscriptions: { added: [g1, g2], updated: [], removed: [] },
                    profiles: { added: [], updated: [updatedProfile], removed: [] },
                },
            }),
        }),
    });
    assert.equal(res.status, 200);
    assert.deepEqual(await res.json(), { success: true, code: 'SAVED' });
    assert.equal(db.subscriptions.size, 5);
    assert.deepEqual(db.profiles.get('aggregator_global').manualNodes, [aggNode.id, g1.id, g2.id, echConn.id, zenConn.id]);
});

test('guestSync cannot replace or delete a manual source with a guest-shaped ID', async () => {
    const guest = guestRow(1, 'http://fixture.invalid:443');
    const manual = { ...guest, options: {} };
    const profile = { id: 'aggregator_global', customId: 'aggregator-global', enabled: true, subscriptions: [], manualNodes: [guest.id] };
    for (const remove of [false, true]) {
        const { env } = createMemoryEnv([manual], [profile]);
        const request = new Request('https://misub.invalid/api/sba/guest-sync', {
            method: 'POST', headers: { Origin: 'https://misub.invalid', Cookie: 'fixture-auth' },
            body: JSON.stringify({ operationId: '1'.repeat(32), sourceSha: 'a'.repeat(40),
                before: { subscriptions: [manual], profiles: [profile] }, diff: {
                    subscriptions: { added: [], updated: remove ? [] : [guest], removed: remove ? [guest.id] : [] },
                    profiles: { added: [], updated: [{ ...profile, manualNodes: remove ? [] : [guest.id] }], removed: [] },
                } }),
        });
        assert.equal((await guestSync({ request, env })).status, 400);
    }
});

test('guestSync rejects tampering with non-guest nodes, unverified nodes, or concurrent edits', async () => {
    const aggNode = { id: 'proxy_runtime_node_1', kind: 'proxy_uri', enabled: true, input: 'trojan://agg@192.0.2.1:443#agg', url: 'trojan://agg@192.0.2.1:443#agg' };
    const baseProfile = {
        id: 'aggregator_global',
        customId: 'aggregator-global',
        name: 'Aggregator Global',
        enabled: true,
        subscriptions: [],
        manualNodes: [aggNode.id],
    };
    const { env } = createMemoryEnv([aggNode], [baseProfile]);
    const g1 = guestRow(1, 'http://tok1@proxy.ur.example:443?security=tls&sni=proxy.ur.example#UR-STD-1');

    // Attempt to drop aggNode from manualNodes -> rejected 400 SCOPE
    const dropAgg = await guestSync({
        env,
        request: new Request('https://misub.invalid/api/sba/guest-sync', {
            method: 'POST',
            headers: { Origin: 'https://misub.invalid', Cookie: 'fixture-auth', 'Content-Type': 'application/json' },
            body: JSON.stringify({
                operationId: '2'.repeat(32),
                sourceSha: 'a'.repeat(40),
                before: { subscriptions: [aggNode], profiles: [baseProfile] },
                diff: {
                    subscriptions: { added: [g1], updated: [], removed: [] },
                    profiles: { added: [], updated: [{ ...baseProfile, manualNodes: [g1.id] }], removed: [] },
                },
            }),
        }),
    });
    assert.equal(dropAgg.status, 400);

    // Attempt to push unverified guest node -> rejected 400 SCOPE
    const unverified = await guestSync({
        env,
        request: new Request('https://misub.invalid/api/sba/guest-sync', {
            method: 'POST',
            headers: { Origin: 'https://misub.invalid', Cookie: 'fixture-auth', 'Content-Type': 'application/json' },
            body: JSON.stringify({
                operationId: '3'.repeat(32),
                sourceSha: 'a'.repeat(40),
                before: { subscriptions: [aggNode], profiles: [baseProfile] },
                diff: {
                    subscriptions: { added: [{ ...g1, probe_status: 'unchecked' }], updated: [], removed: [] },
                    profiles: { added: [], updated: [{ ...baseProfile, manualNodes: [aggNode.id, g1.id] }], removed: [] },
                },
            }),
        }),
    });
    assert.equal(unverified.status, 400);

    // Stale before snapshot -> rejected 409 CONCURRENT_EDIT
    const stale = await guestSync({
        env,
        request: new Request('https://misub.invalid/api/sba/guest-sync', {
            method: 'POST',
            headers: { Origin: 'https://misub.invalid', Cookie: 'fixture-auth', 'Content-Type': 'application/json' },
            body: JSON.stringify({
                operationId: '4'.repeat(32),
                sourceSha: 'a'.repeat(40),
                before: { subscriptions: [], profiles: [baseProfile] },
                diff: {
                    subscriptions: { added: [g1], updated: [], removed: [] },
                    profiles: { added: [], updated: [{ ...baseProfile, manualNodes: [aggNode.id, g1.id] }], removed: [] },
                },
            }),
        }),
    });
    assert.equal(stale.status, 409);
});
