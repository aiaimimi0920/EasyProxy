import { act, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'

import { setToken } from '../api/client'
import { jsonResponse, mockFetch } from '../test/http'
import type { DebugSummaryResponse } from '../types'
import DebugPanel from './DebugPanel'

const summaryPath = '/api/debug/summary'
const detailsPath = '/api/debug'
const summary = {
  node_health: {
    total: 629, effective_available: 510, pending: 12, blacklisted: 21, upstream_auth_failed: 9,
    by_protocol: { hysteria2: { total: 7, effective_available: 0 }, tuic: { total: 2, effective_available: 0 } },
  },
  connection_diagnostics: {
    total_failures: 45, cancelled_ignored: 8, retry_attempts: 13, suppressed_logs: 4,
    by_category: { io_timeout: 11, no_healthy_proxy: 34 }, by_source: { pool_select_udp_protocol: 27 },
  },
  source_sync: {
    enabled: true, manifest_healthy: false, fallback_active: true,
    last_sync: '2026-12-20T04:30:00Z', last_success: '0001-01-01T00:00:00Z',
    last_manifest_fetch: { attempts: 3, elapsed_ms: 7312, fetch_timeouts: 2, body_timeouts: 1 },
  },
} satisfies DebugSummaryResponse

const details = {
  total_calls: 4, total_success: 3, success_rate: 75,
  nodes: [{
    tag: 'tag-a', name: '示例节点', mode: 'hybrid', failure_count: 1, success_count: 3,
    last_error: 'private-message', active_connections: 0,
    timeline: [{ time: '2026-12-20T04:30:00Z', success: true, destination: 'private.invalid:443' }],
  }],
}

beforeEach(() => { vi.useFakeTimers() })
afterEach(() => {
  vi.useRealTimers()
  setToken(null)
})

async function tick(ms = 5000) {
  await act(async () => { await vi.advanceTimersByTimeAsync(ms) })
}

async function openPanel() {
  const panel = render(<DebugPanel />)
  await tick(0)
  return panel
}

async function click(name: string) {
  fireEvent.click(screen.getByRole('button', { name }))
  await tick(0)
}

it('polls only the authenticated summary and displays counts, not private data', async () => {
  setToken('test-session')
  const fetch = mockFetch().mockImplementation(async () => jsonResponse({ ...summary, ...details }))
  await openPanel()
  await tick()

  expect(fetch.mock.calls.map(([path]) => path)).toEqual([summaryPath, summaryPath])
  expect(fetch.mock.calls[0][1]).toMatchObject({
    credentials: 'include', headers: { Authorization: 'Bearer test-session' }, cache: 'no-store',
  })
  expect(screen.queryByRole('textbox')).not.toBeInTheDocument()
  expect(document.body).not.toHaveTextContent(/示例节点|private|总调用数/)
  expect(screen.getByText('510 / 629')).toBeInTheDocument()
  expect(screen.getByText('黑名单').parentElement).toHaveTextContent('21')
  expect(screen.getByText('上游鉴权隔离').parentElement).toHaveTextContent('9')
  expect(screen.getByText(/Hysteria2 ·/).parentElement).toHaveTextContent('0 / 7')
  expect(screen.getByText(/TUIC ·/).parentElement).toHaveTextContent('0 / 2')
  expect(screen.getByText(/本次运行累计无候选/)).toHaveTextContent('27 次')
  expect(screen.getByText(/不代表断网或回退次数/)).toBeInTheDocument()
  expect(screen.getByText(/请先检查 Hysteria2/)).toBeInTheDocument()
  expect(screen.getByText('重试次数').parentElement).toHaveTextContent('13')
  expect(screen.getAllByRole('listitem').map(item => item.textContent)).toEqual(['无可用代理 34', '读写超时 11'])
  expect(screen.getByText('尝试次数').parentElement).toHaveTextContent('3')
  expect(screen.getByText('7312 ms')).toBeInTheDocument()
  expect(screen.getByText('请求超时').parentElement).toHaveTextContent('2')
  expect(screen.getByText('读取响应体超时').parentElement).toHaveTextContent('1')
  expect(screen.getByText('已降级至备用订阅')).toBeInTheDocument()
  expect(screen.getByText('最近成功：暂无记录')).toBeInTheDocument()
})

it('shows only known cause and phase labels and rejects malformed counts', async () => {
  const data = {
    ...summary,
    node_health: { ...summary.node_health, by_protocol: {
      ...summary.node_health.by_protocol,
      http: { total: 6, effective_available: 0, unavailable_by_cause: { upstream_auth: 2, http_forbidden: 3, 'private-cause': 1 } },
      'private-protocol': { total: 1, effective_available: 0, unavailable_by_cause: { other: 1 } },
    } },
    source_sync: { ...summary.source_sync, last_manifest_fetch: {
      ...summary.source_sync.last_manifest_fetch, tls_handshake_timeouts: 1, header_timeouts: 1,
    } },
  }
  mockFetch(jsonResponse(data), jsonResponse({ ...data, node_health: { ...data.node_health, by_protocol: {
    ...data.node_health.by_protocol, http: { total: 6, effective_available: 0, unavailable_by_cause: { upstream_auth: -2 } },
  } } }))
  await openPanel()
  fireEvent.click(screen.getByText('按协议查看不可用原因'))
  expect(screen.getByText('HTTP 403 拒绝访问 3 · 上游鉴权失败 2')).toBeVisible()
  expect(screen.getByText('已定位的请求超时：TLS 握手 1 · 等待响应头 1')).toBeVisible()
  expect(document.body).not.toHaveTextContent('private-')
  await tick()
  expect(screen.getByRole('alert')).toHaveTextContent('诊断摘要加载失败')
})

it('loads only details while opted in, keeps search and expanded logs on refresh, then drops them', async () => {
  const fetch = mockFetch(jsonResponse(summary), jsonResponse(details), jsonResponse(details), jsonResponse(summary))
  await openPanel()
  await click('显示节点明细')
  expect(screen.getByText('75.0%')).toBeInTheDocument()
  expect(screen.queryByText('当前节点池')).not.toBeInTheDocument()
  expect(screen.queryByText('private.invalid:443')).not.toBeInTheDocument()

  const search = screen.getByRole('textbox')
  fireEvent.change(search, { target: { value: 'missing' } })
  expect(screen.getByText('没有匹配的节点')).toBeInTheDocument()
  fireEvent.change(search, { target: { value: 'PRIVATE-MESSAGE' } })
  fireEvent.click(screen.getByRole('checkbox', { name: '示例节点' }))
  await tick()
  expect(screen.getByText('private-message')).toBeInTheDocument()
  expect(screen.getByText('private.invalid:443')).toBeInTheDocument()
  expect(search).toHaveValue('PRIVATE-MESSAGE')

  await click('收起节点明细')
  expect(document.body).not.toHaveTextContent(/示例节点|private|总调用数/)
  expect(screen.getByText('当前节点池')).toBeInTheDocument()
  expect(fetch.mock.calls.map(([path]) => path)).toEqual([summaryPath, detailsPath, detailsPath, summaryPath])
})

function deferredResponse() {
  let resolve!: (response: Response) => void
  const promise = new Promise<Response>((done) => { resolve = done })
  return { promise, resolve }
}

it('skips overlapping polls, aborts on switch and unmount, and ignores late replies in both modes', async () => {
  const first = deferredResponse()
  const second = deferredResponse()
  const last = deferredResponse()
  const fetch = mockFetch().mockReturnValueOnce(first.promise).mockReturnValueOnce(second.promise).mockReturnValueOnce(last.promise)
  const panel = await openPanel()
  await tick(10000)
  expect(screen.getByRole('button', { name: '手动刷新' })).toBeDisabled()
  await click('显示节点明细')
  expect(fetch.mock.calls[0][1]?.signal?.aborted).toBe(true)
  await tick(10000)
  await click('收起节点明细')
  expect(fetch.mock.calls[1][1]?.signal?.aborted).toBe(true)

  await act(async () => {
    second.resolve(jsonResponse(details))
    first.resolve(jsonResponse({}, 503))
  })
  await tick()
  expect(screen.getByRole('status', { name: '正在加载' })).toBeInTheDocument()
  expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  expect(screen.queryByText('示例节点')).not.toBeInTheDocument()
  panel.unmount()
  expect(fetch.mock.calls[2][1]?.signal?.aborted).toBe(true)
  last.resolve(jsonResponse(summary))
  await tick()
  expect(fetch.mock.calls.map(([path]) => path)).toEqual([summaryPath, detailsPath, summaryPath])
})

it('never falls back to private data on an error or malformed response, and supports paused manual recovery', async () => {
  const fetch = mockFetch(jsonResponse({ error: 'private-message' }, 404), jsonResponse(details), jsonResponse(summary))
  await openPanel()
  expect(screen.getByRole('alert')).toHaveTextContent('HTTP 404')
  expect(document.body).not.toHaveTextContent('private-message')
  fireEvent.click(screen.getByRole('checkbox', { name: /自动刷新/ }))
  await tick(10000)
  expect(fetch).toHaveBeenCalledOnce()
  await click('手动刷新')
  expect(screen.getByRole('alert')).toHaveTextContent('诊断摘要加载失败')
  expect(document.body).not.toHaveTextContent('示例节点')
  await click('手动刷新')
  expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  expect(screen.getByText('当前节点池')).toBeInTheDocument()
  expect(fetch.mock.calls.map(([path]) => path)).toEqual([summaryPath, summaryPath, summaryPath])
})

it('distinguishes no data, disabled and pending sync without diagnosing a past selection miss as a current outage', async () => {
  const empty: DebugSummaryResponse = {
    node_health: {
      total: 0, effective_available: 0, pending: 0, blacklisted: 0, upstream_auth_failed: 0,
      by_protocol: { hysteria2: { total: 0, effective_available: 0 }, tuic: { total: 0, effective_available: 0 } },
    },
    connection_diagnostics: {
      total_failures: 0, cancelled_ignored: 0, retry_attempts: 0, suppressed_logs: 0, by_category: {}, by_source: {},
    },
  }
  const idle = {
    ...summary.source_sync, fallback_active: false,
    last_manifest_fetch: { attempts: 0, elapsed_ms: 0, fetch_timeouts: 0, body_timeouts: 0 },
  }
  mockFetch(
    jsonResponse(empty),
    jsonResponse({ ...empty, source_sync: { ...idle, enabled: false } }),
    jsonResponse({ ...empty, source_sync: idle }),
    jsonResponse({ ...summary, node_health: {
      ...summary.node_health, by_protocol: { ...summary.node_health.by_protocol, tuic: { total: 2, effective_available: 1 } },
    } }),
  )
  await openPanel()
  expect(screen.getByText('当前节点池为空')).toBeInTheDocument()
  expect(screen.getByText('暂无连接失败记录')).toBeInTheDocument()
  expect(screen.getByText(/本次运行累计无候选/)).toHaveTextContent('0 次')
  expect(screen.getByText('暂无清单同步状态')).toBeInTheDocument()
  await tick()
  expect(screen.getByText('清单同步未启用')).toBeInTheDocument()
  await tick()
  expect(screen.getByText('已启用，暂无清单拉取记录')).toBeInTheDocument()
  expect(screen.queryByText('清单异常')).not.toBeInTheDocument()
  await tick()
  expect(screen.getByText('1 / 2')).toBeInTheDocument()
  expect(screen.queryByText(/请先检查 Hysteria2/)).not.toBeInTheDocument()
})
