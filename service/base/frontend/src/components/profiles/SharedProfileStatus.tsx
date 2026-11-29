import { useEffect, useState } from 'react'

import { fetchGatewayStatus } from '../../api/client'
import { fetchLocalServerStatus } from '../../api/localServer'
import type { ForwardingProfile, GatewayStatus, LocalServerStatus } from '../../types'

interface Props {
  saved: ForwardingProfile
  revision: number
}

function selectionSummary(profile: ForwardingProfile): string {
  const tiers = (profile.selection_tiers ?? []).map((tier) => {
    if (tier.kind === 'country') return `${tier.country} 优先`
    return tier.kind === 'latency' ? '延时优先' : '稳定优先'
  })
  return tiers.length ? [...tiers, '通用池'].join(' → ') : '未设置优先级，保留通用池原有选节点行为'
}

function Metric({ label, value }: { label: string; value: string }) {
  return (
    <div role="group" aria-label={label} className="rounded-lg bg-base-200/50 p-3">
      <div className="text-xs text-base-content/60">{label}</div>
      <div className="mt-1 font-semibold">{value}</div>
    </div>
  )
}

export default function SharedProfileStatus({ saved, revision }: Props) {
  const [refresh, setRefresh] = useState(0)
  const [snapshot, setSnapshot] = useState<{
    device: LocalServerStatus | null
    gateway: GatewayStatus | null
    time: string
  } | null>(null)

  useEffect(() => {
    let active = true
    void Promise.all([
      fetchLocalServerStatus().catch(() => null),
      fetchGatewayStatus().catch(() => null),
    ]).then(([device, gateway]) => {
      if (active) setSnapshot({ device, gateway, time: new Date().toLocaleTimeString() })
    })
    return () => { active = false }
  }, [refresh, revision])

  const deviceEnabled = snapshot?.device?.enabled
  const gateway = snapshot?.gateway
  let tun = '未知（未取得 TUN 运行态）'
  if (gateway?.mode === 'tun') {
    if (gateway.enabled === false) tun = '未启用'
    else if (gateway.enabled === true && gateway.applied === false) tun = '未应用'
    else if (gateway.enabled === true && gateway.applied === true && typeof gateway.tun_ready === 'boolean') tun = gateway.tun_ready ? '已就绪' : '未就绪'
  } else if (gateway?.mode === 'transparent') tun = '当前网关为 Transparent，非 TUN'

  return (
    <section aria-label="共享配置适用范围与状态" className="space-y-3 rounded-lg border border-base-300/50 p-4 text-sm">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="font-semibold">开关与适用范围</h3>
        <button type="button" className="btn btn-xs btn-ghost" onClick={() => {
          setSnapshot(null)
          setRefresh((value) => value + 1)
        }}>刷新运行快照</button>
      </div>
      <div className="grid gap-2 sm:grid-cols-2">
        <Metric label="设备分流（运行快照）" value={typeof deviceEnabled === 'boolean' ? deviceEnabled ? '开启' : '关闭' : '未知（读取中或不可用）'} />
        <Metric label="共享配置开关（已保存）" value={`${saved.enabled ? '开启' : '关闭'} · 修订 ${revision}`} />
        <Metric label="TUN（运行快照）" value={tun} />
        <Metric label="本次请求实际出口" value="未知（此界面无逐请求出口证据）" />
      </div>
      <p className="text-xs text-base-content/60">
        设备分流来自 local_server 运行快照，不是待重载的设置值；TUN 就绪只表示入口状态，不证明策略已被某次请求使用。
        {snapshot && ` 快照读取于 ${snapshot.time}，不是持续监控；读取失败的项目显示未知。`}
      </p>
      <p className="font-medium">已保存选节点顺序：{selectionSummary(saved)}</p>
      <p className="text-xs text-base-content/60">以下按已保存值解释适用关系，不证明每个运行入口已应用此修订；不含本地未保存修改。</p>
      <div className="rounded-lg bg-base-200/50 p-3">
        {deviceEnabled === false ? (
          <p>设备分流运行快照为关闭：旧版 / 全局 TUN 保留网关 DIRECT / PROXY 规则；其中 PROXY 流量仍读取已保存的共享选节点策略，不受此 Profile 开关控制。</p>
        ) : deviceEnabled === true ? (
          <p>{saved.enabled
            ? '设备分流运行快照为开启：经设备解析选中此共享配置的流量按已保存规则决定 DIRECT / PROXY，仅 PROXY 使用此选节点策略。'
            : '设备分流运行快照为开启：经设备解析选中此已关闭共享配置的常规流量 DIRECT，不使用下方节点优先级。'}独立设备配置不受此共享开关影响。</p>
        ) : (
          <p>设备分流运行态未知，不能判断当前适用哪条路径：关闭时旧版 TUN 的 PROXY 流量仍可使用共享选节点策略；开启时，选中已关闭共享配置的常规流量 DIRECT。</p>
        )}
      </div>
      <details className="text-xs text-base-content/70">
        <summary className="cursor-pointer">其他适用条件与边界</summary>
        <p className="mt-2">普通共享池 / 额外池入口在没有请求级选择指令且已设置优先级时，也会读取共享选节点策略；没有优先级时保留原有池行为。设备独立配置或请求级指令不会被它覆盖。设备分流关闭时，此共享开关仍对应旧智能代理入口的 routing.enabled，但不关闭 TUN；入口是否接管还取决于监听拓扑与重载。优先于 Profile 的专用路由（如 Claude）另行处理。</p>
        <p className="mt-2">选节点仅作用于 PROXY 流量，仍受可用节点、硬筛选、协议约束和回退影响。US / SG 是配置优先级，不证明本次请求的节点国家或出口 IP。</p>
      </details>
    </section>
  )
}
