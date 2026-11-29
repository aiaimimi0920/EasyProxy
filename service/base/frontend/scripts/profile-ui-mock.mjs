// Loopback-only, in-memory UI fixture. Never proxies API calls to a runtime.
import { createServer } from 'vite'

let revision = 1
let device = false
let runtimeUnknown = false
let profile = {
  schema_version: 1, enabled: false, default_strategy: 'stable',
  selection_tiers: [{ kind: 'country', country: 'US' }, { kind: 'country', country: 'SG' }],
  use_default_rules: true, final_policy: 'PROXY', rules: [], rule_providers: [],
  node_filter: { countries: [], regions: [], long_lived: null },
  long_lived: { min_uptime: '2h', min_success_rate: 0.9 }, session: { ttl: '10m' },
}
const resource = () => ({
  profile_scope: 'shared', revision, registry_revision: revision,
  need_reload: false, profile, provider_status: { degraded: false },
})

const server = await createServer({
  envFile: false,
  server: { host: '127.0.0.1', port: 5179, strictPort: true, open: false },
  plugins: [{
    name: 'isolated-profile-ui-fixture',
    configureServer(vite) {
      vite.middlewares.use(async (req, res, next) => {
        const url = new URL(req.url, 'http://127.0.0.1:5179')
        if (!url.pathname.startsWith('/api/') && url.pathname !== '/__mock/state') return next()
        const reply = (data, status = 200) => {
          res.statusCode = status
          res.setHeader('Content-Type', 'application/json; charset=utf-8')
          res.end(JSON.stringify(data))
        }
        if (url.pathname === '/__mock/state' && req.method === 'GET') {
          if (url.searchParams.has('device')) device = url.searchParams.get('device') === 'on'
          if (url.searchParams.has('runtime')) runtimeUnknown = url.searchParams.get('runtime') === 'unknown'
          return reply({ device, runtimeUnknown, revision })
        }
        if (url.pathname === '/api/local-server/profiles/shared') {
          if (req.method === 'GET') return reply(resource())
          if (req.method === 'PUT') {
            try {
              let body = ''
              for await (const chunk of req) body += chunk
              const update = JSON.parse(body)
              if (update.expected_revision !== revision) return reply({ error: 'revision_conflict' }, 409)
              profile = update.profile
              revision++
              return reply({ revision, registry_revision: revision, need_reload: false, resource: resource() })
            } catch {
              return reply({ error: 'invalid synthetic input' }, 400)
            }
          }
        }
        if (req.method !== 'GET') return reply({ error: 'mock endpoint not implemented' }, 501)
        switch (url.pathname) {
          case '/api/auth': return reply({ no_password: true })
          case '/api/local-server/status': return runtimeUnknown
            ? reply({ error: 'synthetic status unavailable' }, 503)
            : reply({ enabled: device, dispatcher_ready: device })
          case '/api/gateway/status': return runtimeUnknown
            ? reply({ error: 'synthetic status unavailable' }, 503)
            : reply({ enabled: true, applied: true, mode: 'tun', tun_ready: true })
          case '/api/local-server/devices': return reply({ devices: [] })
          case '/api/local-server/ip-mappings': return reply({ mappings: [] })
          default: return reply({ error: 'no real backend: mock endpoint not implemented' }, 501)
        }
      })
    },
  }],
})
await server.listen()
console.log('Synthetic UI only: http://127.0.0.1:5179/#devices')
console.log('Runtime fixture: /__mock/state?device=on|off&runtime=known|unknown')
