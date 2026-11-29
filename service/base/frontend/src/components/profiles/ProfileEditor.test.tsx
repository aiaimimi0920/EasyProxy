import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, expect, it, vi } from 'vitest'

import { ApiError } from '../../api/client'
import { profileFixture, profileResourceFixture } from '../../test/localServerFixtures'
import ProfileEditor from './ProfileEditor'

const apiMocks = vi.hoisted(() => ({
  fetchSharedProfile: vi.fn(),
  putSharedProfile: vi.fn(),
  fetchDevice: vi.fn(),
  putDeviceProfile: vi.fn(),
  fetchLocalServerStatus: vi.fn(),
  fetchGatewayStatus: vi.fn(),
}))

vi.mock('../../api/localServer', () => apiMocks)
vi.mock('../../api/client', async (original) => ({
  ...await original<typeof import('../../api/client')>(),
  fetchGatewayStatus: apiMocks.fetchGatewayStatus,
}))

beforeEach(() => {
  for (const mock of Object.values(apiMocks)) mock.mockReset()
  apiMocks.fetchLocalServerStatus.mockResolvedValue({ enabled: false, dispatcher_ready: false })
  apiMocks.fetchGatewayStatus.mockResolvedValue({ enabled: true, applied: true, mode: 'tun', tun_ready: true })
  apiMocks.fetchSharedProfile.mockResolvedValue(profileResourceFixture({
    profile_scope: 'shared',
    device_id: undefined,
    revision: 4,
    profile: profileFixture(),
  }))
  apiMocks.putSharedProfile.mockResolvedValue({
    revision: 5,
    registry_revision: 6,
    need_reload: false,
    resource: profileResourceFixture({ profile_scope: 'shared', device_id: undefined, revision: 5 }),
  })
})

it.each([[false, false], [true, false], [false, true], [true, true]])('separates device routing %s from shared profile %s', async (enabled, sharedEnabled) => {
  apiMocks.fetchLocalServerStatus.mockResolvedValue({ enabled, dispatcher_ready: enabled })
  apiMocks.fetchSharedProfile.mockResolvedValue(profileResourceFixture({
    revision: 4,
    profile: profileFixture({ enabled: sharedEnabled, selection_tiers: [{ kind: 'country', country: 'US' }, { kind: 'country', country: 'SG' }] }),
  }))
  render(<ProfileEditor scope={{ kind: 'shared' }} onClose={vi.fn()} />)
  await waitFor(() => expect(screen.getByRole('group', { name: '设备分流（运行快照）' })).toHaveTextContent(enabled ? '开启' : '关闭'))
  expect(screen.getByRole('group', { name: '共享配置开关（已保存）' })).toHaveTextContent(sharedEnabled ? '开启' : '关闭')
  expect(screen.getByRole('group', { name: 'TUN（运行快照）' })).toHaveTextContent('已就绪')
  expect(screen.getByRole('group', { name: '本次请求实际出口' })).toHaveTextContent('未知')
  expect(screen.getByLabelText('第一级策略优先国家（两位代码）')).toHaveValue('US')
  expect(screen.getByLabelText('第二级策略优先国家（两位代码）')).toHaveValue('SG')
  expect(screen.getByText(enabled ? sharedEnabled ? /流量按已保存规则决定 DIRECT/ : /选中此已关闭共享配置的常规流量 DIRECT/ : /PROXY 流量仍读取已保存的共享选节点策略/)).toBeVisible()
  expect(screen.getByText(/下方表单：已读取的保存值/)).toBeVisible()
})

it('keeps the saved switch and tiers separate from drafts, status refresh, save and reload', async () => {
  vi.spyOn(window, 'confirm').mockReturnValue(true)
  render(<ProfileEditor scope={{ kind: 'shared' }} onClose={vi.fn()} />)
  await userEvent.click(await screen.findByRole('checkbox', { name: '启用此配置' }))
  await userEvent.selectOptions(screen.getByLabelText('第一级策略'), 'latency')
  expect(screen.getByText(/下方表单：未保存草稿/)).toBeVisible()
  expect(screen.getByRole('group', { name: '共享配置开关（已保存）' })).toHaveTextContent('开启')
  expect(screen.getByRole('group', { name: '共享配置开关（编辑值）' })).toHaveTextContent('关闭')
  apiMocks.fetchLocalServerStatus.mockResolvedValue({ enabled: true, dispatcher_ready: true })
  await userEvent.click(screen.getByRole('button', { name: '刷新运行快照' }))
  await waitFor(() => expect(screen.getByRole('group', { name: '设备分流（运行快照）' })).toHaveTextContent('开启'))
  expect(apiMocks.fetchSharedProfile).toHaveBeenCalledOnce()
  expect(screen.getByLabelText('第一级策略')).toHaveValue('latency')
  apiMocks.putSharedProfile.mockResolvedValue({ revision: 5, need_reload: false })
  await userEvent.click(screen.getByRole('button', { name: '保存配置' }))
  expect(await screen.findByText('配置已保存')).toBeVisible()
  expect(screen.getByRole('group', { name: '共享配置开关（已保存）' })).toHaveTextContent('关闭')
  expect(screen.getByText(/已保存选节点顺序：延时优先/)).toBeVisible()
  await userEvent.click(screen.getByRole('checkbox', { name: '启用此配置' }))
  apiMocks.fetchSharedProfile.mockResolvedValue(profileResourceFixture({ revision: 6, profile: profileFixture({ enabled: true }) }))
  await userEvent.click(screen.getByRole('button', { name: '重新加载' }))
  expect(await screen.findByText(/下方表单：已读取的保存值 · 修订 6/)).toBeVisible()
  expect(screen.getByRole('checkbox', { name: '启用此配置' })).toBeChecked()
  expect(screen.getByLabelText('第一级策略')).toHaveValue('disabled')
})

it('clears failed runtime refreshes to unknown instead of retaining a ready or disabled claim', async () => {
  render(<ProfileEditor scope={{ kind: 'shared' }} onClose={vi.fn()} />)
  await waitFor(() => expect(screen.getByRole('group', { name: 'TUN（运行快照）' })).toHaveTextContent('已就绪'))
  apiMocks.fetchLocalServerStatus.mockRejectedValue(new Error('offline'))
  apiMocks.fetchGatewayStatus.mockRejectedValue(new Error('offline'))
  await userEvent.click(screen.getByRole('button', { name: '刷新运行快照' }))
  await waitFor(() => expect(screen.getByRole('group', { name: '设备分流（运行快照）' })).toHaveTextContent('未知'))
  expect(screen.getByRole('group', { name: 'TUN（运行快照）' })).toHaveTextContent('未知')
  expect(screen.getByText(/不能判断当前适用哪条路径/)).toBeVisible()
  expect(screen.getByRole('checkbox', { name: '启用此配置' })).toBeChecked()
})

it('retains the last read values and draft after a failed profile reload', async () => {
  vi.spyOn(window, 'confirm').mockReturnValue(true)
  render(<ProfileEditor scope={{ kind: 'shared' }} onClose={vi.fn()} />)
  await userEvent.click(await screen.findByRole('checkbox', { name: '启用此配置' }))
  apiMocks.fetchSharedProfile.mockRejectedValue(new Error('synthetic reload failure'))
  await userEvent.click(screen.getByRole('button', { name: '重新加载' }))
  expect(await screen.findByRole('alert')).toHaveTextContent('synthetic reload failure')
  expect(screen.getByText(/未保存草稿/)).toBeVisible()
  expect(screen.getByRole('group', { name: '共享配置开关（已保存）' })).toHaveTextContent('开启')
  expect(screen.getByRole('checkbox', { name: '启用此配置' })).not.toBeChecked()
})

it('does not present a saved-but-pending reload as already running', async () => {
  apiMocks.putSharedProfile.mockResolvedValue({ revision: 5, need_reload: true })
  render(<ProfileEditor scope={{ kind: 'shared' }} onClose={vi.fn()} />)
  await userEvent.click(await screen.findByRole('checkbox', { name: '启用此配置' }))
  await userEvent.click(screen.getByRole('button', { name: '保存配置' }))
  expect(await screen.findByText('配置已保存，仍需重载')).toBeVisible()
  expect(screen.getByText(/不将保存成功视为已运行/)).toBeVisible()
  expect(screen.getByRole('group', { name: '本次请求实际出口' })).toHaveTextContent('未知')
})

it('saves the explicit scope with the server revision', async () => {
  const onClose = vi.fn()
  render(<ProfileEditor scope={{ kind: 'shared' }} onClose={onClose} />)

  await userEvent.click(await screen.findByRole('checkbox', { name: '启用此配置' }))
  await userEvent.click(screen.getByRole('button', { name: '保存配置' }))

  expect(apiMocks.putSharedProfile).toHaveBeenCalledWith(expect.objectContaining({ enabled: false }), 4)
  expect(onClose).not.toHaveBeenCalled()
})

it('keeps local input when the server reports a revision conflict', async () => {
  apiMocks.putSharedProfile.mockRejectedValue(new ApiError('revision_conflict', 409, { current_revision: 9 }))
  render(<ProfileEditor scope={{ kind: 'shared' }} onClose={vi.fn()} />)

  const enabled = await screen.findByRole('checkbox', { name: '启用此配置' })
  await userEvent.click(enabled)
  await userEvent.click(screen.getByRole('button', { name: '保存配置' }))

  expect(await screen.findByRole('alert')).toHaveTextContent('配置已被其他操作修改')
  expect(enabled).not.toBeChecked()
})

it('does not discard dirty input when reload confirmation is rejected', async () => {
  vi.spyOn(window, 'confirm').mockReturnValue(false)
  render(<ProfileEditor scope={{ kind: 'shared' }} onClose={vi.fn()} />)

  const enabled = await screen.findByRole('checkbox', { name: '启用此配置' })
  await userEvent.click(enabled)
  await userEvent.click(screen.getByRole('button', { name: '重新加载' }))

  expect(apiMocks.fetchSharedProfile).toHaveBeenCalledOnce()
  expect(enabled).not.toBeChecked()
})


it('keeps tier edits and dirty state after CAS conflict or rejected navigation', async () => {
  vi.spyOn(window, 'confirm').mockReturnValue(false)
  const onClose = vi.fn()
  apiMocks.putSharedProfile.mockRejectedValue(new ApiError('revision_conflict', 409, { current_revision: 9 }))
  render(<ProfileEditor scope={{ kind: 'shared' }} onClose={onClose} />)
  await userEvent.selectOptions(await screen.findByLabelText('第一级策略'), 'latency')
  await userEvent.selectOptions(screen.getByLabelText('第二级策略'), 'stability')
  await userEvent.click(screen.getByRole('button', { name: '保存配置' }))
  expect(await screen.findByRole('alert')).toHaveTextContent('配置已被其他操作修改')
  expect(apiMocks.putSharedProfile).toHaveBeenCalledWith(expect.objectContaining({ selection_tiers: [{ kind: 'latency' }, { kind: 'stability' }] }), 4)
  await userEvent.click(screen.getByRole('button', { name: '重新加载' }))
  await userEvent.click(screen.getByRole('button', { name: '关闭' }))
  expect(apiMocks.fetchSharedProfile).toHaveBeenCalledOnce()
  expect(onClose).not.toHaveBeenCalled()
  expect(screen.getByLabelText('第一级策略')).toHaveValue('latency')
  expect(screen.getByLabelText('第二级策略')).toHaveValue('stability')
  expect(screen.getByRole('button', { name: '保存配置' })).toBeEnabled()
})

it('saves independent tiers with the device revision and preserves other settings', async () => {
  const profile = profileFixture({ default_strategy: 'session', selection_tiers: [{ kind: 'country', country: 'JP' }] })
  apiMocks.fetchDevice.mockResolvedValue({ profile: profileResourceFixture({ revision: 7, profile }) })
  apiMocks.putDeviceProfile.mockResolvedValue({ revision: 8, registry_revision: 9, need_reload: false })
  render(<ProfileEditor scope={{ kind: 'device', deviceId: 'laptop' }} onClose={vi.fn()} />)
  await userEvent.selectOptions(await screen.findByLabelText('第二级策略'), 'stability')
  await userEvent.click(screen.getByRole('button', { name: '保存配置' }))
  expect(apiMocks.putDeviceProfile).toHaveBeenCalledWith('laptop', { ...profile, selection_tiers: [{ kind: 'country', country: 'JP' }, { kind: 'stability' }] }, 7)
  expect(await screen.findByText('配置已保存')).toBeVisible()
  expect(screen.getByRole('button', { name: '保存配置' })).toBeDisabled()
})
