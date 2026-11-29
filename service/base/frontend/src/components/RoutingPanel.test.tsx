import { act, fireEvent, render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import RoutingPanel from './RoutingPanel'

const apiMocks = vi.hoisted(() => ({
  fetchRoutingConfig: vi.fn(),
  updateRoutingConfig: vi.fn(),
  fetchRoutingStatus: vi.fn(),
  fetchGatewayStatus: vi.fn(),
  triggerReload: vi.fn(),
}))

vi.mock('../api/client', () => apiMocks)

beforeEach(() => {
  for (const mock of Object.values(apiMocks)) mock.mockReset()
  apiMocks.fetchRoutingConfig.mockResolvedValue({
    enabled: true,
    listen: '127.0.0.1:22324',
    default_strategy: 'stable',
    use_default_rules: true,
    final_policy: 'PROXY',
    rules: [],
    rule_providers: [],
    long_lived_min_uptime: '2h',
    long_lived_min_success_rate: 0.9,
    session_ttl: '10m',
    future_topology: { mode: 'mixed' },
  })
  apiMocks.fetchRoutingStatus.mockResolvedValue({
    enabled: true,
    rule_count: 0,
    sticky_buckets: { cn: 'node-a' },
    sticky_sessions: { session: 'node-b' },
  })
  apiMocks.fetchGatewayStatus.mockResolvedValue({
    enabled: true,
    applied: true,
    mode: 'tun',
    listen: '0.0.0.0:15001',
    interface: 'easyproxy0',
    stack: 'mixed',
    mtu: 1500,
    tun_ready: true,
    ipv4: true,
    ipv6: true,
    tcp: true,
    udp: true,
    dns: true,
    direct_connections: 4,
    proxy_connections: 7,
    direct_fallbacks: 2,
    active_connections: 1,
  })
  apiMocks.updateRoutingConfig.mockResolvedValue({ message: 'saved', need_reload: false })
})

it('uses ProfileForm while preserving legacy listener settings on save', async () => {
  render(<RoutingPanel />)

  await userEvent.click(await screen.findByRole('checkbox', { name: '启用此配置' }))
  await userEvent.click(screen.getByRole('button', { name: '保存配置' }))

  expect(apiMocks.updateRoutingConfig).toHaveBeenCalledWith(expect.objectContaining({
    enabled: false,
    listen: '127.0.0.1:22324',
    future_topology: { mode: 'mixed' },
  }))
  expect(screen.getByText('当前粘性绑定')).toBeInTheDocument()
  expect(screen.getByText('node-a')).toBeInTheDocument()
  expect(screen.getByText('node-b')).toBeInTheDocument()
  expect(screen.getByText('局域网网关')).toBeInTheDocument()
  expect(screen.getByText('easyproxy0')).toBeInTheDocument()
  expect(screen.getByText('TUN 就绪')).toBeInTheDocument()
  expect(screen.getByText('IPv6')).toBeInTheDocument()
  expect(screen.getByText('UDP / QUIC')).toBeInTheDocument()
  expect(screen.getByText('DNS 劫持')).toBeInTheDocument()
  expect(screen.getByText('2 次 DIRECT 回退')).toBeInTheDocument()
})

function deferredStatus() {
  let resolve!: (value: { enabled: boolean; rule_count: number }) => void
  let reject!: (error: Error) => void
  const promise = new Promise<{ enabled: boolean; rule_count: number }>((done, fail) => {
    resolve = done
    reject = fail
  })
  return { promise, resolve, reject }
}

describe('routing status observations', () => {
  beforeEach(() => { vi.useFakeTimers() })
  afterEach(() => { vi.useRealTimers() })

  const badge = () => screen.getByRole('status', { name: '分流状态' })
  const open = async () => { await act(async () => { render(<RoutingPanel />) }) }
  const poll = async () => { await act(async () => { await vi.advanceTimersByTimeAsync(5000) }) }
  const save = async () => {
    fireEvent.click(screen.getByRole('checkbox', { name: '启用此配置' }))
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: '保存配置' })) })
  }

  it('distinguishes a pending first read from explicitly disabled status', async () => {
    const first = deferredStatus()
    apiMocks.fetchRoutingStatus.mockReturnValueOnce(first.promise)
    await open()
    expect(badge()).toHaveTextContent('状态读取中')
    expect(badge()).not.toHaveTextContent('未启用')
    await act(async () => { first.resolve({ enabled: false, rule_count: 0 }) })
    expect(badge()).toHaveTextContent('未启用')
  })

  it.each(['rejected', null, undefined, {}, { enabled: 'false' }])('keeps an unavailable first read unknown, then recovers: %j', async (response) => {
    if (response === 'rejected') apiMocks.fetchRoutingStatus.mockRejectedValueOnce(new Error('offline'))
    else apiMocks.fetchRoutingStatus.mockResolvedValueOnce(response)
    await open()
    expect(badge()).toHaveTextContent('状态未知')
    expect(badge()).not.toHaveTextContent('未启用')
    await poll()
    expect(badge()).toHaveTextContent('已启用 · 0 条规则')
    expect(apiMocks.updateRoutingConfig).not.toHaveBeenCalled()
    expect(apiMocks.triggerReload).not.toHaveBeenCalled()
  })

  it.each([true, false])('invalidates a previous successful observation on polling failure: enabled=%s', async (enabled) => {
    apiMocks.fetchRoutingStatus.mockResolvedValueOnce({ enabled, rule_count: 3, sticky_buckets: { cn: 'node-a' } })
    await open()
    expect(badge()).toHaveTextContent(enabled ? '已启用 · 3 条规则' : '未启用')
    if (enabled) expect(screen.getByText('node-a')).toBeInTheDocument()
    apiMocks.fetchRoutingStatus.mockRejectedValueOnce(new Error('offline'))
    await poll()
    expect(badge()).toHaveTextContent('状态未知')
    expect(badge()).not.toHaveTextContent(/已启用|未启用/)
    expect(screen.queryByText('当前粘性绑定')).not.toBeInTheDocument()
    expect(screen.getByText('TUN 就绪')).toBeInTheDocument()
  })

  it.each(['success', 'failure'])('ignores an older poll after a newer observation: %s', async (outcome) => {
    await open()
    const older = deferredStatus()
    apiMocks.fetchRoutingStatus.mockReturnValueOnce(older.promise)
    await poll()
    if (outcome === 'success') apiMocks.fetchRoutingStatus.mockRejectedValueOnce(new Error('newer read failed'))
    else apiMocks.fetchRoutingStatus.mockResolvedValueOnce({ enabled: false, rule_count: 0 })
    await poll()
    const expected = outcome === 'success' ? '状态未知' : '未启用'
    expect(badge()).toHaveTextContent(expected)
    await act(async () => {
      if (outcome === 'success') older.resolve({ enabled: true, rule_count: 99 })
      else older.reject(new Error('older read failed'))
    })
    expect(badge()).toHaveTextContent(expected)
    await poll()
    expect(badge()).toHaveTextContent('已启用 · 0 条规则')
  })

  it('does not let a delayed initial config load overwrite a newer status poll', async () => {
    const config = await apiMocks.fetchRoutingConfig()
    let finishConfig!: (value: typeof config) => void
    apiMocks.fetchRoutingConfig.mockReturnValueOnce(new Promise((resolve) => { finishConfig = resolve }))
    await open()
    apiMocks.fetchRoutingStatus.mockResolvedValueOnce({ enabled: false, rule_count: 0 })
    await poll()
    await act(async () => { finishConfig(config) })
    expect(badge()).toHaveTextContent('未启用')
  })

  it('keeps a saved draft and reload requirement separate from failed status reads', async () => {
    await open()
    apiMocks.updateRoutingConfig.mockResolvedValueOnce({ message: '配置已保存', need_reload: true })
    apiMocks.fetchRoutingStatus.mockRejectedValueOnce(new Error('offline'))
    await save()
    expect(screen.getByText('配置已保存')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '点击重载' })).toBeEnabled()
    expect(screen.getByRole('checkbox', { name: '启用此配置' })).not.toBeChecked()
    expect(badge()).toHaveTextContent('状态未知')
    expect(screen.getByText(/不能据此判断某次请求实际出口/)).toBeInTheDocument()
  })

  it.each(['success', 'failure'])('waits for a new post-reload observation and ignores pre-reload polls: %s', async (outcome) => {
    await open()
    apiMocks.updateRoutingConfig.mockResolvedValueOnce({ message: '配置已保存', need_reload: true })
    await save()
    const older = deferredStatus()
    apiMocks.fetchRoutingStatus.mockReturnValueOnce(older.promise)
    await poll()
    let finishReload!: () => void
    apiMocks.triggerReload.mockReturnValueOnce(new Promise<void>((resolve) => { finishReload = resolve }))
    fireEvent.click(screen.getByRole('button', { name: '点击重载' }))
    expect(badge()).toHaveTextContent('状态读取中')
    const readsBeforeReload = apiMocks.fetchRoutingStatus.mock.calls.length
    await poll()
    expect(apiMocks.fetchRoutingStatus).toHaveBeenCalledTimes(readsBeforeReload)
    await act(async () => { older.resolve({ enabled: true, rule_count: 99 }) })
    expect(badge()).toHaveTextContent('状态读取中')
    await act(async () => { finishReload() })
    if (outcome === 'success') apiMocks.fetchRoutingStatus.mockResolvedValueOnce({ enabled: false, rule_count: 0 })
    else apiMocks.fetchRoutingStatus.mockRejectedValueOnce(new Error('post-reload read failed'))
    await act(async () => { await vi.advanceTimersByTimeAsync(1500) })
    expect(badge()).toHaveTextContent(outcome === 'success' ? '未启用' : '状态未知')
    expect(screen.queryByRole('button', { name: '点击重载' })).not.toBeInTheDocument()
    expect(apiMocks.triggerReload).toHaveBeenCalledTimes(1)
    expect(apiMocks.updateRoutingConfig).toHaveBeenCalledTimes(1)
  })

  it('retains the reload requirement when triggering reload fails', async () => {
    await open()
    apiMocks.updateRoutingConfig.mockResolvedValueOnce({ message: '配置已保存', need_reload: true })
    await save()
    apiMocks.triggerReload.mockRejectedValueOnce(new Error('reload failed'))
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: '点击重载' })) })
    expect(screen.getByRole('alert')).toHaveTextContent('reload failed')
    expect(screen.getByRole('button', { name: '点击重载' })).toBeEnabled()
    expect(badge()).toHaveTextContent('状态未知')
    await poll()
    expect(badge()).toHaveTextContent('已启用 · 0 条规则')
  })

  it('cancels delayed reload reads on unmount', async () => {
    let unmount!: () => void
    await act(async () => { ({ unmount } = render(<RoutingPanel />)) })
    apiMocks.updateRoutingConfig.mockResolvedValueOnce({ message: '配置已保存', need_reload: true })
    await save()
    apiMocks.triggerReload.mockResolvedValueOnce({})
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: '点击重载' })) })
    const readsBeforeUnmount = apiMocks.fetchRoutingStatus.mock.calls.length
    unmount()
    await act(async () => { await vi.advanceTimersByTimeAsync(5000) })
    expect(apiMocks.fetchRoutingStatus).toHaveBeenCalledTimes(readsBeforeUnmount)
  })
})
