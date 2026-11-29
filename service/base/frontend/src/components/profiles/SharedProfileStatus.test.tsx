import { act, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, expect, it, vi } from 'vitest'

import { profileFixture } from '../../test/localServerFixtures'
import type { GatewayStatus, LocalServerStatus } from '../../types'
import SharedProfileStatus from './SharedProfileStatus'

const api = vi.hoisted(() => ({ device: vi.fn(), gateway: vi.fn() }))
vi.mock('../../api/localServer', () => ({ fetchLocalServerStatus: api.device }))
vi.mock('../../api/client', () => ({ fetchGatewayStatus: api.gateway }))

beforeEach(() => {
  api.device.mockReset().mockResolvedValue({ enabled: true })
  api.gateway.mockReset()
})

it.each([
  [{ mode: 'tun', enabled: true, applied: true, tun_ready: true }, '已就绪'],
  [{ mode: 'tun', enabled: true, applied: true, tun_ready: false }, '未就绪'],
  [{ mode: 'tun', enabled: true, applied: false, tun_ready: true }, '未应用'],
  [{ mode: 'tun', enabled: false, applied: false }, '未启用'],
  [{ mode: 'transparent', enabled: true, applied: true }, '非 TUN'],
  [{ mode: 'tun', enabled: true, applied: true }, '未知'],
  [{ mode: 'tun', tun_ready: true }, '未知'],
  [{}, '未知'],
])('reports TUN fields independently without inferring an actual exit: %o', async (gateway, expected) => {
  api.gateway.mockResolvedValue(gateway)
  render(<SharedProfileStatus saved={profileFixture()} revision={1} />)
  await waitFor(() => expect(screen.getByRole('group', { name: '设备分流（运行快照）' })).toHaveTextContent('开启'))
  expect(screen.getByRole('group', { name: 'TUN（运行快照）' })).toHaveTextContent(expected)
  expect(screen.getByRole('group', { name: '本次请求实际出口' })).toHaveTextContent('未知')
  expect(screen.getByText(/未设置优先级，保留通用池原有选节点行为/)).toBeVisible()
})

it('does not let a late previous refresh overwrite a newer runtime snapshot', async () => {
  let oldDevice!: (value: LocalServerStatus) => void
  let oldGateway!: (value: GatewayStatus) => void
  api.device.mockReturnValueOnce(new Promise<LocalServerStatus>((resolve) => { oldDevice = resolve }))
  api.gateway.mockReturnValueOnce(new Promise<GatewayStatus>((resolve) => { oldGateway = resolve }))
  api.device.mockResolvedValue({ enabled: false })
  api.gateway.mockResolvedValue({ enabled: true, mode: 'tun', applied: false })
  render(<SharedProfileStatus saved={profileFixture()} revision={1} />)
  await userEvent.click(screen.getByRole('button', { name: '刷新运行快照' }))
  await waitFor(() => expect(screen.getByRole('group', { name: '设备分流（运行快照）' })).toHaveTextContent('关闭'))
  await act(async () => {
    oldDevice({ enabled: true, dispatcher_ready: true })
    oldGateway({ enabled: true, applied: true, mode: 'tun', tun_ready: true })
  })
  expect(screen.getByRole('group', { name: '设备分流（运行快照）' })).toHaveTextContent('关闭')
  expect(screen.getByRole('group', { name: 'TUN（运行快照）' })).toHaveTextContent('未应用')
})

it('keeps independent API failures unknown instead of deriving device mode from TUN or tiers', async () => {
  api.device.mockRejectedValue(new Error('offline'))
  api.gateway.mockResolvedValue({ enabled: true, applied: true, mode: 'tun', tun_ready: true })
  render(<SharedProfileStatus saved={profileFixture({ enabled: false, selection_tiers: [{ kind: 'country', country: 'US' }] })} revision={1} />)
  await waitFor(() => expect(screen.getByRole('group', { name: 'TUN（运行快照）' })).toHaveTextContent('已就绪'))
  expect(screen.getByRole('group', { name: '设备分流（运行快照）' })).toHaveTextContent('未知')
  expect(screen.getByText(/不能判断当前适用哪条路径/)).toBeVisible()
})
