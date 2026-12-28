import type { DebugSummaryResponse } from '../types'

const failureLabels = {
  no_healthy_proxy: '无可用代理',
  upstream_auth: '上游鉴权失败',
  io_timeout: '读写超时',
  deadline_exceeded: '超过时限',
  dial_refused: '连接被拒绝',
  network_unreachable: '网络不可达',
  remote_circuit_open: '远端熔断',
  conn_reset: '连接重置',
  early_eof: '连接提前结束',
  canceled: '连接已取消',
  local_closed: '本地连接已关闭',
  other: '其他',
}

function Metric({ label, value }: { label: string; value: number | string }) {
  return (
    <div className="min-w-0">
      <dt className="text-xs text-base-content/65">{label}</dt>
      <dd className="text-xl font-bold tabular-nums mt-1 [overflow-wrap:anywhere]">{value}</dd>
    </div>
  )
}

function syncTime(value: string) {
  if (!value || value === '0001-01-01T00:00:00Z') return '暂无记录'
  const time = new Date(value)
  return Number.isNaN(time.getTime()) ? '未知' : time.toLocaleString('zh-CN')
}

function ManifestStatus({ sync }: { sync: DebugSummaryResponse['source_sync'] }) {
  if (!sync) return <p>暂无清单同步状态</p>
  if (!sync.enabled) return <p>清单同步未启用</p>
  const stats = sync.last_manifest_fetch
  if (!stats.attempts) return <p>已启用，暂无清单拉取记录</p>

  return (
    <>
      <div className="flex gap-2 flex-wrap">
        <span className={`badge badge-soft ${sync.manifest_healthy ? 'badge-success' : 'badge-error'}`}>
          {sync.manifest_healthy ? '清单正常' : '清单异常'}
        </span>
        <span className={`badge badge-soft ${sync.fallback_active ? 'badge-warning' : 'badge-neutral'}`}>
          {sync.fallback_active ? '已降级至备用订阅' : '未降级'}
        </span>
      </div>
      <dl className="grid grid-cols-2 md:grid-cols-4 gap-4">
        <Metric label="尝试次数" value={stats.attempts} />
        <Metric label="总耗时（含重试等待）" value={`${stats.elapsed_ms} ms`} />
        <Metric label="请求超时" value={stats.fetch_timeouts} />
        <Metric label="读取响应体超时" value={stats.body_timeouts} />
      </dl>
      <div className="flex flex-wrap gap-x-6 gap-y-1 text-xs text-base-content/65">
        <span>最近同步：{syncTime(sync.last_sync)}</span>
        <span>最近成功：{syncTime(sync.last_success)}</span>
      </div>
    </>
  )
}

export default function DebugSummary({ data }: { data: DebugSummaryResponse }) {
  const { node_health: health, connection_diagnostics: diag } = data
  const { hysteria2, tuic } = health.by_protocol
  const udpMisses = diag.by_source.pool_select_udp_protocol ?? 0
  const checkProtocols = udpMisses > 0 && health.total > 0 && !hysteria2.effective_available && !tuic.effective_available
  const failures = Object.entries(failureLabels)
    .map(([key, label]) => ({ label, count: diag.by_category[key] ?? 0 }))
    .filter(({ count }) => count > 0)
    .sort((a, b) => b.count - a.count)
    .slice(0, 4)

  return (
    <div className="grid grid-cols-1 lg:grid-cols-2 gap-4 text-sm">
      <section className="lg:col-span-2 rounded-xl bg-base-200/50 border border-base-300/40 p-4 space-y-4">
        <h3 className="font-semibold text-base">当前节点池</h3>
        <dl className="grid grid-cols-2 md:grid-cols-4 gap-4">
          <Metric label="有效可用 / 总数" value={`${health.effective_available} / ${health.total}`} />
          <Metric label="待首次检查" value={health.pending} />
          <Metric label="黑名单" value={health.blacklisted} />
          <Metric label="上游鉴权隔离" value={health.upstream_auth_failed} />
        </dl>
        <p className="text-xs text-base-content/65">
          {health.total ? '待检查、黑名单和鉴权隔离可能重叠，不能相加。' : '当前节点池为空'}
        </p>
      </section>

      <section className="rounded-xl border border-base-300/60 p-4 space-y-4">
        <h3 className="font-semibold text-base">UDP 协议筛选</h3>
        <dl className="grid grid-cols-2 gap-4">
          <Metric label="Hysteria2 · 当前有效 / 总数" value={`${hysteria2.effective_available} / ${hysteria2.total}`} />
          <Metric label="TUIC · 当前有效 / 总数" value={`${tuic.effective_available} / ${tuic.total}`} />
        </dl>
        <p>本次运行累计无候选 <strong className="tabular-nums">{udpMisses}</strong> 次</p>
        <p className="text-xs text-base-content/65">只计协议筛选后没有候选节点的情况，不代表断网或回退次数。</p>
        {checkProtocols && (
          <p className="alert alert-warning alert-soft text-sm">若仍出现无候选，请先检查 Hysteria2 和 TUIC 节点的配置及健康状态。</p>
        )}
      </section>

      <section className="rounded-xl border border-base-300/60 p-4 space-y-4">
        <h3 className="font-semibold text-base">连接诊断 · 本次运行累计</h3>
        <dl className="grid grid-cols-2 gap-4">
          <Metric label="失败事件" value={diag.total_failures} />
          <Metric label="重试次数" value={diag.retry_attempts} />
          <Metric label="已忽略的取消" value={diag.cancelled_ignored} />
          <Metric label="已抑制的日志" value={diag.suppressed_logs} />
        </dl>
        {failures.length ? (
          <div>
            <h4 className="text-xs text-base-content/65 mb-2">主要失败分类</h4>
            <ul className="flex flex-wrap gap-2">
              {failures.map(({ label, count }) => (
                <li key={label} className="rounded-lg bg-base-200 px-2 py-1 text-xs">{label} {count}</li>
              ))}
            </ul>
          </div>
        ) : <p>{diag.total_failures ? '暂无失败分类' : '暂无连接失败记录'}</p>}
      </section>

      <section className="lg:col-span-2 rounded-xl border border-base-300/60 p-4 space-y-4">
        <h3 className="font-semibold text-base">最近一次清单拉取</h3>
        <ManifestStatus sync={data.source_sync} />
      </section>
    </div>
  )
}
