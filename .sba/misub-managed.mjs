// Copied beside the approved MiSub Functions router, never into its repository.
import { authMiddleware } from './modules/auth-middleware.js';
import { invalidateD1CollectionCache } from './storage-adapter.js';
import { canonicalJSONStringify } from '../src/shared/backup-format.js';
import { readBody } from './sba-body.mjs';

const profileId = 'aggregator-global';
const managed = id => typeof id === 'string' && /^(proxy_runtime_node|conn_ech_workers_pref)_\d+$/.test(id);
const guestManaged = id => typeof id === 'string' && /^proxy_guest_node_\d+$/.test(id);
const supportedGuestUri = value => typeof value === 'string' && value.length > 0 && value.length <= 8192 &&
    !/\s/.test(value) && /^(?:http|wireguard|wg|socks5|vless|vmess|trojan|ss|ssr|hysteria|hysteria2|hy2|anytls):\/\/\S+$/i.test(value);
const response = (status, code) => Response.json({ success: status === 200, code }, {
    status, headers: { 'Cache-Control': 'no-store' },
});
const same = (left, right) => canonicalJSONStringify(left) === canonicalJSONStringify(right);
const sorted = rows => [...rows].sort((a, b) => a.id.localeCompare(b.id));

function collection(rows) {
    if (!Array.isArray(rows) || rows.length > 100000 || rows.some(row => !row || typeof row !== 'object' ||
        Array.isArray(row) || typeof row.id !== 'string' || !row.id || row.id === 'main') ||
        new Set(rows.map(row => row.id)).size !== rows.length) throw new Error('invalid');
    return rows;
}

function changes(value, allowed = managed) {
    if (!value || Object.keys(value).sort().join(',') !== 'added,removed,updated' ||
        !Array.isArray(value.removed) || value.removed.some(id => !allowed(id))) throw new Error('invalid');
    const added = collection(value.added), updated = collection(value.updated);
    const ids = [...added, ...updated].map(row => row.id).concat(value.removed);
    if (new Set(ids).size !== ids.length) throw new Error('invalid');
    return { added, updated, removed: value.removed };
}

async function applyDiff(env, before, subscriptions, profiles, allSources) {
    const db = env.MISUB_DB;
    const statements = [];
    for (const [table, diff] of [['subscriptions', subscriptions], ['profiles', profiles]]) {
        const current = await db.prepare(`SELECT id, data FROM ${table}`).all();
        if (current.success !== true || !Array.isArray(current.results)) return response(503, 'READ_UNKNOWN');
        const rows = collection(current.results.map(row => JSON.parse(row.data)));
        if (rows.some((row, i) => row.id !== current.results[i].id) ||
            !same(sorted(rows), sorted(before[table]))) return response(409, 'CONCURRENT_EDIT');
        const ids = new Set(rows.map(row => row.id));
        if (diff.added.some(row => ids.has(row.id)) || diff.updated.some(row => !ids.has(row.id)) ||
            diff.removed.some(id => !ids.has(id))) return response(409, 'CONCURRENT_EDIT');
        // Recheck raw rows inside the transaction. A mismatched snapshot raises a SQL error
        // (SQLite evaluates only the selected CASE arm), aborting the entire batch.
        statements.push(db.prepare(`SELECT CASE WHEN count(*) = ? THEN 1 ELSE json('stale') END FROM ${table}`).bind(rows.length));
        for (let i = 0; i < rows.length; i += 40) {
            const part = current.results.slice(i, i + 40);
            statements.push(db.prepare(`SELECT CASE WHEN count(*) = ? THEN 1 ELSE json('stale') END FROM ${table}
                WHERE (id, data) IN (VALUES ${part.map(() => '(?, ?)').join(',')})`)
                .bind(part.length, ...part.flatMap(row => [row.id, row.data])));
        }
    }
    // Deliberately bypass handleMisubsSave: it probes every existing source,
    // launches notifications and clears unrelated caches even for a diff.
    // Use the same row format as the pinned adapter, with <= 80 bindings per mutation.
    for (let i = 0; i < allSources.length; i += 40) {
        const part = allSources.slice(i, i + 40);
        statements.push(db.prepare(`INSERT OR REPLACE INTO subscriptions (id, data, updated_at) VALUES
            ${part.map(() => '(?, ?, CURRENT_TIMESTAMP)').join(',')}`).bind(...part.flatMap(row => [row.id, JSON.stringify(row)])));
    }
    for (let i = 0; i < subscriptions.removed.length; i += 80) {
        const ids = subscriptions.removed.slice(i, i + 80);
        statements.push(db.prepare(`DELETE FROM subscriptions WHERE id IN (${ids.map(() => '?').join(',')})`).bind(...ids));
    }
    const target = [...profiles.added, ...profiles.updated][0];
    statements.push(db.prepare('INSERT OR REPLACE INTO profiles (id, data, updated_at) VALUES (?, ?, CURRENT_TIMESTAMP)')
        .bind(target.id, JSON.stringify(target)));
    const results = await db.batch(statements);
    invalidateD1CollectionCache(db, 'subscriptions');
    invalidateD1CollectionCache(db, 'profiles');
    if (results.length !== statements.length || results.some(row => row.success !== true)) return response(503, 'SYNC_UNKNOWN');
    return response(200, 'SAVED');
}

export async function managedSync({ request, env }) {
    if (request.method !== 'POST') return response(405, 'METHOD');
    if (request.headers.get('Origin') !== new URL(request.url).origin) return response(403, 'ORIGIN');
    if (!await authMiddleware(request, env)) return response(401, 'AUTH');
    if (!env.MISUB_DB) return response(503, 'STORAGE');
    try {
        const body = await readBody(request);
        if (body === null) return response(413, 'SIZE');
        if (Object.keys(body).sort().join(',') !== 'before,diff,operationId,sourceSha' ||
            !/^[a-f0-9]{32}$/.test(body.operationId) || body.sourceSha !== env.SBA_RELEASE_SHA ||
            Object.keys(body.before).sort().join(',') !== 'profiles,subscriptions' ||
            Object.keys(body.diff).sort().join(',') !== 'profiles,subscriptions') return response(400, 'INPUT');
        const before = { subscriptions: collection(body.before.subscriptions), profiles: collection(body.before.profiles) };
        const subscriptions = changes(body.diff.subscriptions, managed), profiles = changes(body.diff.profiles, managed);
        const allSources = [...subscriptions.added, ...subscriptions.updated];
        if (allSources.some(row => !managed(row.id) || !['proxy_uri', 'connector'].includes(row.kind) || row.enabled !== true ||
            typeof row.input !== 'string' || !row.input || row.input !== row.url)) return response(400, 'SCOPE');
        if (profiles.removed.length || profiles.added.length + profiles.updated.length !== 1) return response(400, 'SCOPE');
        const target = [...profiles.added, ...profiles.updated][0];
        if (target.customId !== profileId || target.enabled !== true || !Array.isArray(target.manualNodes) ||
            !Array.isArray(target.subscriptions) || target.subscriptions.length) return response(400, 'SCOPE');
        const existing = before.profiles.filter(row => row.id === target.id || row.customId === profileId);
        if (existing.length > 1 || existing.length === 1 && (existing[0].id !== target.id ||
            existing[0].customId !== profileId || !profiles.updated.length) || !existing.length && !profiles.added.length) return response(400, 'SCOPE');
        return await applyDiff(env, before, subscriptions, profiles, allSources);
    } catch {
        return response(503, 'SYNC_UNKNOWN');
    }
}

export async function guestSync({ request, env }) {
    if (request.method !== 'POST') return response(405, 'METHOD');
    if (request.headers.get('Origin') !== new URL(request.url).origin) return response(403, 'ORIGIN');
    if (!await authMiddleware(request, env)) return response(401, 'AUTH');
    if (!env.MISUB_DB) return response(503, 'STORAGE');
    try {
        const body = await readBody(request);
        if (body === null) return response(413, 'SIZE');
        if (Object.keys(body).sort().join(',') !== 'before,diff,operationId,sourceSha' ||
            !/^[a-f0-9]{32}$/.test(body.operationId) || body.sourceSha !== env.SBA_RELEASE_SHA ||
            Object.keys(body.before).sort().join(',') !== 'profiles,subscriptions' ||
            Object.keys(body.diff).sort().join(',') !== 'profiles,subscriptions') return response(400, 'INPUT');
        const before = { subscriptions: collection(body.before.subscriptions), profiles: collection(body.before.profiles) };
        const subscriptions = changes(body.diff.subscriptions, guestManaged);
        if (before.subscriptions.some(row => guestManaged(row.id) && (row.kind !== 'proxy_uri' ||
            row.options?.managed_by !== 'easyproxy_guest_sources'))) return response(400, 'SCOPE');
        const profiles = changes(body.diff.profiles, () => false);
        const allSources = [...subscriptions.added, ...subscriptions.updated];
        if (allSources.some(row => !guestManaged(row.id) || row.kind !== 'proxy_uri' || row.enabled !== true ||
            row.probe_status !== 'verified' || row.detected_kind !== 'proxy_uri' ||
            row.options?.managed_by !== 'easyproxy_guest_sources' ||
            !supportedGuestUri(row.input) || row.input !== row.url || row.input !== row.probe_input)) return response(400, 'SCOPE');
        if (profiles.removed.length || profiles.added.length + profiles.updated.length !== 1) return response(400, 'SCOPE');
        const target = [...profiles.added, ...profiles.updated][0];
        if (target.customId !== profileId || target.enabled !== true || !Array.isArray(target.manualNodes) ||
            new Set(target.manualNodes).size !== target.manualNodes.length ||
            !Array.isArray(target.subscriptions) || target.subscriptions.length) return response(400, 'SCOPE');
        const existing = before.profiles.filter(row => row.id === target.id || row.customId === profileId);
        if (existing.length > 1 || existing.length === 1 && (existing[0].id !== target.id ||
            existing[0].customId !== profileId || !profiles.updated.length) || !existing.length && !profiles.added.length) return response(400, 'SCOPE');
        const removedSet = new Set(subscriptions.removed);
        const updatedMap = new Map(allSources.map(row => [row.id, row]));
        const nextSubIds = new Set(
            before.subscriptions.filter(row => !removedSet.has(row.id)).map(row => row.id).concat(subscriptions.added.map(row => row.id))
        );
        if (target.manualNodes.some(id => guestManaged(id) && (!nextSubIds.has(id) || (updatedMap.has(id) && updatedMap.get(id).enabled !== true)))) {
            return response(400, 'SCOPE');
        }
        if (existing.length === 1) {
            const prevNonGuest = (existing[0].manualNodes || []).filter(id => !guestManaged(id));
            const nextNonGuest = target.manualNodes.filter(id => !guestManaged(id));
            if (!same(prevNonGuest, nextNonGuest)) return response(400, 'SCOPE');
            const prevRest = { ...existing[0], manualNodes: [], subscriptions: [] };
            const nextRest = { ...target, manualNodes: [], subscriptions: [] };
            delete prevRest.sortIndex;
            delete nextRest.sortIndex;
            if (!same(prevRest, nextRest)) return response(400, 'SCOPE');
        } else if (target.manualNodes.some(id => !guestManaged(id))) {
            return response(400, 'SCOPE');
        }
        return await applyDiff(env, before, subscriptions, profiles, allSources);
    } catch {
        return response(503, 'SYNC_UNKNOWN');
    }
}
