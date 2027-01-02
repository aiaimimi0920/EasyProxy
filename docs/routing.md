# EasyProxy 路由、透明网关与 GeoIP

## 适用范围

用于区分普通代理、智能分流和透明网关的请求路径，以及定位选点失败、地区识别与重载问题。

## 目录

- [智能分流](#smart-routing)
- [选路失败诊断](#selection-diagnostics)
- [默认网关分流](#default-gateway-routing)
- [透明网关](#transparent-gateway)
- [Claude 域名专享线路](#claude-domain-route)
- [受保护代理身份](#protected-proxy-clients)
- [GeoIP 数据来源](#geoip-data-sources)

<a id="smart-routing"></a>

## 智能分流入口

先区分三个问题：**哪个监听接收请求，目标应该直连还是代理，走代理时允许选哪些节点**。分流器解析请求参数和策略，池负责选择与拨号；不是所有进入普通代理池的连接都会经过分流器。

### 哪个入口会启动？

| 配置 | 主入口与分流器 |
| --- | --- |
| 未启用 Local Server 和智能分流 | 按 `mode` 构建普通入口，没有节点不能按分流空池模式启动 |
| 仅开启 `routing.enabled`，`routing.listen` 为空或等于主地址 | 分流器接管主地址，不重复绑定普通池入口（A） |
| 仅开启 `routing.enabled`，另设不同监听地址 | 分流器单独监听（B）；`pool` / `hybrid` 仍可保留原共享入口。容器中需发布实际使用的端口 |
| 开启 `local_server.enabled` | 只保留设备分流入口。要求 `mode: pool`、`listener.protocol: mixed` 且无额外监听；即使另设地址也不保留普通池入口 |

Local Server 依次选取 `local_server.listen`、`routing.listen` 和 `listener` 的地址。前两项都填写时必须一致。普通分流在空池空闲状态下不绑定分流端口；Local Server 即使没有上游也能处理直连。其 `routing.enabled` 表示共享 Profile 开关，不能据此判断独立 Profile 或分流器是否工作。检查 `GET /api/routing/status` 的 `dispatcher_ready`，再结合实际监听和一次请求判断。

入口判定见 [dispatch.go](../service/base/internal/config/dispatch.go)，运行条件见 [routing_controller_config.go](../service/base/internal/app/routing_controller_config.go)。设备身份和共享策略见 [Local Server](local-server.md#local-server)。TUN 另有 [网关规则路径](#default-gateway-routing)。

### 请求如何选路？

1. HTTP、CONNECT 或 SOCKS5 请求先经过入口认证。分流入口可读取下文的请求参数；普通池不提供同样的指令解析。
2. 规则判断目标走 `DIRECT` 还是 `PROXY`。`nosplit` 要求代理，不代表允许跳过健康或权限检查。
3. 代理池先执行硬性筛选，再在候选中按策略选择。即使没有显式请求参数，也会应用默认地区排除等约束。`auto`、`stable`、`session` 的选择范围不同，不是所有流量都锁在同一个节点上。

### Long-lived rating (B rule)

A node is "long-lived" when the runtime self-measures it as stable, not when an
upstream labels it. The rule, per node:

```
now - firstSeenAt >= routing.long_lived.min_uptime (default 2h)
  AND reported success rate >= routing.long_lived.min_success_rate (default 0.9)
  AND currently effective-available
```

Thresholds are configurable and hot-applied to existing monitor entries; zero
values restore the defaults above without rebuilding sing-box.

### Stickiness semantics

- **stable buckets** — keyed by the normalized filter and preferred protocol
  families, namespaced by Profile ID/revision and selection tier when present.
  Within that same namespace, the default entry (no filter) is one bucket;
  `cc=US` is another; `jp` is another.
  All traffic in a bucket shares one node; on failure the bucket promotes the
  next best healthy candidate. A manually pinned tag (`pin=`) is used if it is a
  live candidate, otherwise it falls through to bucket promotion (auto fail-over
  to the next stable node).
- **session bindings** — keyed by the client-supplied session key, or the client
  source IP when no key is given, and namespaced by Profile ID/revision and
  selection tier when present. See [device selection tiers](local-server.md#device-selection-tiers).
  Idle bindings expire after `routing.session.ttl`
  (default 10m). If the bound node dies mid-session the session is rebound to a
  new candidate (stickiness is necessarily broken on death).

Expiry is lazy (a sweep runs at most once per TTL on access), so there is no
per-pool cleanup goroutine.

### 默认代理的地区排除

通用代理池（包括默认 HTTP/SOCKS、透明网关及额外的通用池监听入口）不自动选择
节点元数据识别为中国 `CN`、香港 `HK`、澳门 `MO` 的节点。此约束先于国家优先级、
延迟/稳定性层级与通用池回退执行；没有其他可用候选时，不会重新放入这些节点。
节点仍保留在订阅、列表和健康检查中，不标记为故障或从配置删除。

支持参数的入口仍接受显式地区请求，例如 `cc=CN`、`cc=HK`、`cc=MO`、`hk`
或 `X-Proxy-Country: MO`。`pin=<tag>` / `pin-strict=<tag>` 只对指定节点豁免地区排除；
普通 pin 失效后的自动候选仍遵守排除规则，strict pin 仍失败关闭。
单独指定 `stable`、`session`、`sid`、`nosplit` 不豁免地区排除。Profile 内的默认地区筛选
和优先层级也不视为本次请求的显式参数。独立节点端口与内部 bootstrap 池不等同于通用池。
以上豁免不跳过鉴权、健康状态、协议或其他硬性筛选。

本规则不改变目标站点的 DIRECT/PROXY 分流，也不改变既有无可用节点时的直连策略。
[构建节点元数据](../service/base/internal/builder/builder.go) 时，明确的 URnetwork 地区提示优先，其次才是启用的 GeoIP 查询，无法确定时归入 `other`。GeoIP 不会另开 `/jp` 等管理接口。
节点接入地址的地区不等于网站看到的最终出口地区，因此这不是对所有实际出口的地理保证。

### 分流入口的请求参数

Two public request channels are merged in increasing priority:
**path/username < HTTP header**. The dispatcher also has an internal bound
overlay, but no public configuration currently exposes port-bound directives.

#### HTTP 路径前缀

```
CONNECT stable+us/example.com:443
GET http://<proxy>/session+sid=job42/...
```

Tokens (case-insensitive, `+`-separated):

| Token | Meaning |
|-------|---------|
| `auto` / `stable` / `session` | strategy |
| `jp` `kr` `us` `hk` `tw` `other` | region filter (repeatable) |
| `cc=US` | country ISO filter (repeatable) |
| `long` / `nolong` | long-lived filter on/off |
| `pin=<tag>` | preferred node pin; eligible alternatives may be used on failure |
| `pin-strict=<tag>` | required node tag; fails closed rather than selecting another node |
| `sid=<key>` | session key |
| `split` / `nosplit` | enable/disable splitting (nosplit = force PROXY) |

#### HTTP 请求头

`X-Proxy-Strategy`, `X-Proxy-Country`, `X-Proxy-Region`, `X-Proxy-Long-Lived`,
`X-Proxy-Pin`, `X-Proxy-Session`, `X-Proxy-Split`.

There is no strict-pin HTTP header. Use the `pin-strict=<tag>` token in the
path/username channel for a required node. It remains subject to eligibility
and hard filters; it does not force an unavailable node to become usable.
Unlike ordinary `pin=`, it never permits failover to a different tag.

`X-Proxy-Split: off` disables splitting (force all-proxy; common for crawlers).

#### SOCKS5 (username carries the token)

SOCKS5 has no headers, so the directive token rides in the **username** field
(common proxy-pool convention), with the exact same token syntax as the path
prefix:

```
socks5h://stable+us+sid=job42@<proxy>:22323
```

以下是普通分流入口的认证规则。Local Server 使用 [统一凭据和设备身份](local-server.md#local-server)，不要把设备 ID 当作密码。

- SOCKS password must equal `listener.password`.
- The username's leading segment (before the first `+`) is compared to
  `listener.username`; everything after `+` is the directive token.
- When no proxy auth is configured, the username is used purely as the token.

### 分流配置示例

```yaml
routing:
  enabled: true                  # 普通分流默认关闭；地址相同才接管
  # listen: 0.0.0.0:22323        # 留空则接管 listener 的 host:port
  default_strategy: stable       # 默认入口策略：stable / session / auto
  use_default_rules: true        # 附加内置“中国直连”默认规则集
  final_policy: PROXY            # 兜底策略：DIRECT / PROXY
  rules:                         # 自定义规则，按顺序优先于默认集
    - "DOMAIN-SUFFIX,example.com,DIRECT"
    - "GEOIP,CN,DIRECT"
  rule_providers:                # 远程规则集（失败软处理，按 interval 刷新）
    - url: "https://example.com/direct-domains.txt"
      policy: DIRECT
      behavior: domain           # domain | classical
      interval: 24h
  long_lived:
    min_uptime: 2h
    min_success_rate: 0.9
  session:
    ttl: 10m
```

规则按 `routing.rules`、`routing.rule_files`、`routing.rule_providers`、可选内置规则的顺序匹配，未命中再取 `routing.final_policy`。示例的远端地址是占位符，不需要时请删除整个 `rule_providers`。
`final_policy` is stored separately from parsed rules, so legacy/default `FINAL`
entries cannot silently override the configured authoritative fallback.

When routing is enabled in pure `multi-port` mode, the builder still creates the
global `proxy-pool` outbound for the dispatcher, while leaving the per-node
listeners unchanged and omitting the ordinary global pool inbound.

That legacy behavior applies only while Local Server is disabled. Enabling
Local Server requires `mode: pool`, `listener.protocol: mixed`, and no
`extra_listeners`, so a second listener cannot bypass device Profile selection.

For Docker deployments, an empty `routing.listen` uses route A and the existing
published listener port. A different route-B port must also be explicitly
published by Docker/Compose; changing YAML alone cannot expose a container port.

### Observability

- `GET /api/routing/status` — enabled flag, listen, default strategy, final
  policy, active rule count, and the current sticky bucket / session bindings.
- `GET /api/debug` and `GET /api/nodes` — each node now also reports
  `long_lived` and `uptime_seconds`.

### Runtime update and reload contract

The following matrix describes compatible legacy routing edits while the runtime is available; Local Server Profile/CAS behavior is documented in [local-server.md](local-server.md). A pending reload or topology incompatibility can require a reload instead of hot application.

The management API applies edits with the cheapest sufficient mechanism
(`RoutingController.ApplyHot` in `routing_controller.go`):

| Edit | Effect |
|---|---|
| rules / rule_providers / final_policy / default_strategy | **Hot-applied** to the running engine + dispatcher. No restart, no dropped connections. `need_reload=false`. |
| long-lived `min_uptime` / `min_success_rate` | **Hot-applied** to the live monitor manager and existing entries. `need_reload=false`; zero restores the default threshold. |
| enabled / listen / session TTL | **Needs reload**. boxmgr coordinates the candidate box, dispatcher topology, and monitor listener transactionally; `need_reload=true` and the UI surfaces it. |
| `skip_cert_verify` | The monitor probe manager updates immediately after a successful save, but the settings API still returns `need_reload=true` so sing-box outbound TLS behavior is rebuilt from the candidate. |
| log level / GeoIP enablement, database, or auto-update settings | **Needs reload** through `/api/settings`; these fields are persisted first and applied transactionally with the next box candidate. |
| management probe target / source-sync and subscription topology | Probe settings may update immediately after persistence; source/subscription topology is applied by the follow-up reload, and the settings API reports `need_reload=true` for the full runtime transaction. |
| connector create/update/delete/enable and preferred-IP refresh | Candidate-save first, then automatic source refresh and reload. An edit that arrives during the reload window receives HTTP `409` with `need_reload=true`. |
| node CRUD and enable/disable | Serialized behind the same manager mutation barrier; the operation waits for an active reload and then writes the current config rather than a retired snapshot. |

While a reload transaction is between `PrepareReload` and its final config
commit, settings, routing, and connector HTTP edits are rejected with
`409 Conflict` and `need_reload=true`. Lower-level node/connector mutation
callers are still serialized by the manager barrier. A persisted edit that
loses the reload race is picked up by the follow-up reload rather than being
overwritten by the captured target.

Both routing and management listener runtime state are kept on the same server
object across reloads. A new management address is bound synchronously, its
target config/auth snapshot is applied before activation, and the old listener
is drained asynchronously; a bind failure leaves the old address serving and
aborts the candidate transaction. Handler dependencies are read as local
snapshots before calling reload-capable managers, so a listener rebind cannot
tear an interface value or hold a dependency lock across a reload.

This management HTTP listener drain is not a sing-box connection drain. A full
box reload closes the old instance before starting the candidate to release
its ports, so existing proxy connections can be interrupted. The historical
`subscription_refresh.drain_timeout` setting (shown as “刷新等待余量” in the UI)
is retained as additional manual-refresh wait budget; it does not delay old-box
closure or provide zero-downtime proxy reloads.

### 使用限制

- 分流入口的 GEOIP 规则只比较实际 IP，不为每个域名请求额外阻塞解析；透明网关可同时保留原始目的 IP 和嗅探域名。
- 分流器的 SOCKS5 入口支持 CONNECT，不支持 BIND 或 UDP ASSOCIATE。不能据此推断 TUN 的 UDP 能力。
- 端口绑定的内部指令覆盖不是公开的配置项。请求头没有 strict pin，必须使用路径或用户名中的 `pin-strict=<tag>`。

<a id="default-gateway-routing"></a>

## 默认网关规则分流

### 未启用 Local Server 时的 TUN 规则

`gateway.mode: tun` 的网关分流不要求先开启 HTTP 分流器。不要为了启用网关规则而同时改变普通客户端的监听拓扑。

默认 TUN 网关复用已有规则引擎和配置，匹配顺序为：

1. `routing.rules` 中的手动规则。
2. `routing.rule_files` 中的本地规则。
3. `routing.rule_providers` 中的远程规则，沿用已有定期刷新机制。
4. `routing.use_default_rules` 开启时的内置规则，包括私网、常见国内域名和 `GEOIP,CN,DIRECT`。
5. `gateway.routing.final_policy`，可选 `PROXY` 或 `DIRECT`；不再被内置规则里的 `FINAL,PROXY` 覆盖。

`geoip.enabled` 开启时，TUN 网关加载 `geoip.database_path`。
数据库配置为空或加载失败会明确报错，而不是悄悄让国内 IP 落入代理兜底。
数据库自动更新沿用 `geoip.auto_update_enabled` 与 `geoip.auto_update_interval`。
网关停止时关闭其 GeoIP 查询资源，并停止规则 provider 刷新。

TUN 保留真实目的 IP，同时使用嗅探域名匹配域名规则；不会为了嗅探而用域名
替换真实 IP、丢失 IP-CIDR / GEOIP 判断依据。Fake-IP 的域名还原仍由 sing-box
处理，不把合成地址当作真实国家归属依据。
决定使用 PROXY 后仍向代理链路传递嗅探域名，保留原有代理端域名解析行为；
DIRECT 则使用真实目的 IP，避免再次解析后改变客户端选择的目标。

### 配置示例

以下仅是现有运行配置中的相关片段，不应直接覆盖完整配置或凭据：

```yaml
routing:
  use_default_rules: true
  rules:
    - DOMAIN-SUFFIX,force-direct.example,DIRECT
    - DOMAIN-SUFFIX,force-proxy.example,PROXY

gateway:
  routing:
    final_policy: PROXY
```

未知目标的策略是明确的配置选择，不是可达性探测：

- `PROXY`：未命中直连规则的目标继续代理，保留原默认行为。
- `DIRECT`：未知目标直连，需要用代理规则列表覆盖被墙目标。

此次没有新增“直连失败后自动重发请求”的机制。GeoIP 也不是网站可达性的
充分证明；境外但可直连的网站可加入 DIRECT 规则。Fake-IP / 纯域名目标没有
真实目的 IP 时，需要域名规则覆盖，不能仅依赖 `GEOIP,CN,DIRECT`。

### 验证和上线边界

相关回归覆盖默认网关 TCP / UDP、国内 IP 与嗅探域名并存、手动覆盖、
provider 规则优先级和更新、DIRECT 最终兜底、损坏数据库显式报错，以及
builder 不启用客户端 dispatcher / device profiles。现有客户端参数、profile、
gateway 和 app / boxmgr 回归也应一起运行。

本地代码与构建通过不代表 NAS 已更新。上线需使用新的 Linux 运行程序或镜像，
保留现有运行配置与数据，随后实际核对国内访问出口、需要代理的网站和显式选节点请求。
`local_server` 的 profile 路由与旧式非 TUN 透明 TCP 路径不属于本次修复范围。

<a id="transparent-gateway"></a>

## EasyProxy Transparent Gateway

EasyProxy provides a native Linux TUN gateway and retains the legacy transparent
TCP ingress as a rollback mode. It is
network-fabric independent: physical LAN, Tailscale, 星空组网, and future
overlays only need to route trusted client packets to the NAS. EasyProxy does
not call a Tailscale or 星空组网 API and must not be bound to one interface.

### Runtime Contract

Enable `gateway.enabled` only on a Linux/NAS host that can provide:

- host networking, or an equivalent network namespace with forwarding;
- `CAP_NET_ADMIN` and `CAP_NET_RAW`;
- `iproute2` and `nftables` binaries;
- `/dev/net/tun`, policy routing, and nftables support for TUN mode;
- a kernel with `IP_TRANSPARENT` and nftables TPROXY support only for legacy
  `mode: transparent`;
- an ingress route from each trusted physical/overlay CIDR.

Each enabled TUN address family requires at least one trusted client CIDR from
that family. This prevents an apparently healthy IPv4 or IPv6 mode from silently
capturing no clients.

The container image includes `ip` and `nft`, but gateway deployments must set
`EASY_PROXY_RUN_AS_ROOT=1` and add the two capabilities in compose. Ordinary
proxy deployments remain unprivileged. Do not expose `22323`, `29888`, or the
TPROXY listener to WAN or guest networks.

In `mode: tun`, sing-box owns `easyproxy0`; the host supervisor installs IPv4
and optional IPv6 fwmark routes to that interface for configured trusted
interfaces/CIDRs. TCP, UDP, QUIC, and intercepted DNS use the same EasyProxy
route outbound and node pool. Local/private destinations, marked EasyProxy
egress, DHCP/NDP/multicast, and control-plane traffic are bypassed before
capture. Rules are removed on clean shutdown and before reload or TUN teardown.

In legacy `mode: transparent`, the gateway listens on `gateway.listen` (default
`0.0.0.0:15001`) and captures IPv4 TCP through TPROXY.

### Routing And Failure Policy

TUN TCP and UDP use the same rule engine and node pool as explicit HTTP, HTTPS
CONNECT, and SOCKS5 requests. Sniffed or fake-IP-recovered domains are evaluated
before literal destination IPs. TCP and UDP maintain independent failure cooldowns
so a transport-specific failure does not suppress a working path on the same
node. TCP may retain the configured sticky strategy; UDP uses health-first `auto`
selection so one intermittent node cannot pin the whole gateway. UDP first
uses an effectively available native UDP transport such as Hysteria2 or TUIC.
When none is proven available, it follows `no_available_proxy_policy` rather than
silently handing datagrams to an unverified fallback transport.

The default policy is fail-open:

    usable proxy node -> PROXY
    no usable node    -> DIRECT
    gateway stopped   -> normal host forwarding after rule cleanup

`GET /api/gateway/status` reports mode, TUN interface/stack/MTU, IPv4/IPv6,
TCP/UDP/DNS readiness, listener state, legacy transparent connection counters,
and the last lifecycle error. The endpoint is protected by the existing
management authentication.

The authenticated `GET /api/debug` endpoint also counts native TUN TCP
direct-dial failures. In `connection_diagnostics.by_source`,
`gateway_direct_dial` means a DIRECT decision and
`gateway_direct_fallback_dial` means direct fallback after a PROXY decision.
These are dial attempts, not unique client connections; `top_targets` is the
shared destination summary. This diagnostic does not change routing or
suppress sing-box's connection errors.

In `connection_diagnostics.by_category`, `remote_circuit_open` identifies an
explicit circuit-breaker response from the peer, not a local node blacklist.
`network_unreachable` covers unreachable hosts and networks. Neither category
changes the routing or node health thresholds.

<a id="selection-diagnostics"></a>

### 选路失败诊断

调试面板默认读取 `GET /api/debug/summary`，沿用管理接口认证。`node_health` 是当前池的快照，`pending`、`blacklisted` 和 `upstream_auth_failed` 可能重叠。`connection_diagnostics` 是本次运行累计的事件数，不是独立用户、断网次数或某个日志时间窗的统计。要判断是否还在发生，比较同一实例两次读数的增量。

例如，`by_source.pool_select_udp_protocol` 增长时，先看 `node_health.by_protocol` 中 `hysteria2` 和 `tuic` 的 `effective_available` 与 `total`。若均无可用节点，先核对来源供给、认证和探测结果；若有可用节点，继续排查地区、固定标签、设备策略等限制。协议族统计不代表单次请求一定可用，选点失败也不证明发生了直连回退。

展开“按协议查看不可用原因”可查看 `unavailable_by_cause`。每个不可用节点只归入一项：依次取已确认的上游鉴权隔离、黑名单、待首次检查、最近错误分类。`http_forbidden` 是 HTTP 403，`http_gateway` 是 502/503/504，二者都不是 CONNECT 407。`tls_handshake`、`bad_handshake` 和 `dns_lookup` 分别表示 TLS、协议握手和域名解析错误；已有明确超时等分类的错误仍按原分类计数。最近错误是诊断线索，不是永久失效的结论。

当 Hysteria2 和 TUIC 都无有效节点时，后台复检使用黑名单复检批次的剩余名额，每批最多补查两个最久未测的原生节点，单节点至少间隔 15 分钟。仅复检已检查、未被隔离的节点；恢复后停止补查，不改变协议筛选，也不代表实际 UDP 转发已验证。没有这两类节点时，需要从受信来源补充。

常规周期不超过 3 小时时，SS、VMess、VLESS 节点只有在当轮已有同协议节点探测成功后，才可暂缓复测。正在使用、近期流量验证可用或隔离中的节点不适用。跳过不更新探测时间，不新增失败记录。首次检查、手动探测、重载达标检查和隔离复检不使用这项退避。

- 普通探测超时仍需在相同配置下连续三次，最多暂缓一轮。受管 Aggregator 节点若每轮都确认同一固定上游两次 TCP 拨号超时，连续 2、3、4 轮及以上分别暂缓 1、2、3 轮。按上次实测时间计算，另留半个周期的排队容差；3 小时周期下通常每 6、9、12 小时复测。成功、不同类型的探测结果或超过 24 小时的实测间隔会重置首跳连续计数。重载仅对标签和非空 URI 均不变且新一代实测仍失败的节点沿用计数，不从历史错误文本恢复。
- `node_health.aggregator_local` 仅统计本机受管节点。`first_hop_timeout` 包含首次确认和各冷却等级，`dial_tier_1/2/3` 分列连续失败等级，`dial_deferred_since_probe` 表示上次实测后确实暂缓过的节点数，不代表累计节省次数。`http_auth_previously_healthy` 是 `http_auth_failed` 中有过成功探测的子集，不等于当前可用。
- HTTP 上游 CONNECT 407 仍立即隔离。受管 HTTP 节点在过去 24 小时内探测成功过，且本代最近探测为 407、之后未再失败时，原鉴权冷却期（默认 6 小时）到期后可用后台复检剩余名额补测，每批最多两个。仅成功探测解除隔离；再次 407 重新计时，其他失败不循环补测。

节点总时限到达时，最近错误保留最后的探测阶段，例如 `dial`、`proxy CONNECT`、`tls handshake`、`http probe` 或 `warm http probe`。`dial` 包括出站协议的建连过程，不等于已确认某个物理链路故障。若各目标都返回有类型的网络超时，也计入连续超时；混合拒绝、取消和仅含超时字样的普通错误不计入。首个 HTTP 响应已不合格时直接尝试下一目标，不做预热请求；上游 407 仍立即隔离。

清单拉取的 `last_manifest_fetch` 中，`dial_timeouts`、`tls_handshake_timeouts`、`header_timeouts` 是 `fetch_timeouts` 里能定位到拨号、TLS 和等待响应头的子集，不应重复相加。`body_timeouts` 单列。剩余预算不足以等待下一次退避时直接返回原错误，不再记录无法发出的重试。

摘要不返回节点标识、目标排行、原始错误、订阅地址或时间线。需要定位具体节点时再打开节点明细，或在受控环境对照 `GET /api/nodes` 和 `GET /api/debug`；不要直接分享完整响应。旧版本启动或重载日志可能含代理入口凭据，限制历史日志及备份的访问，更新后轮换受影响的凭据并同步客户端。

An initial pool selection with no eligible member counts once as
`no_healthy_proxy`, even if the gateway subsequently falls back to DIRECT.
`by_source` uses `pool_select_tcp_` or `pool_select_udp_` plus the last hard
gate that eliminated the remaining candidates: `empty`, `tag`, `fingerprint`,
`region`, `auth`, `blacklist`, `network`, `protocol`, `health` or `filter`.
This is not a claim that all nodes failed that gate. Exhausting alternatives
after an actual dial failure does not count a second selection failure.
An HTTP proxy CONNECT 407 is reported as `upstream_auth` at both the pool and
dispatch boundaries; it is not a destination 401/403 or local login failure.

### Docker/NAS Example

    services:
      easy-proxy:
        network_mode: host
        cap_add:
          - NET_ADMIN
          - NET_RAW
        environment:
          EASY_PROXY_RUN_AS_ROOT: "1"
        volumes:
          - ./config.yaml:/var/lib/easyproxy/config/config.yaml
          - ./data:/var/lib/easyproxy

Tailscale and 星空组网 may run as DSM services, host processes, or separate
host-network containers. They are transport adapters only. Configure their
client routes/exit-node behavior so packets arrive at the NAS; configure
EasyProxy with the resulting interface names and trusted CIDRs. Do not put the
gateway behind a Docker bridge and assume it is a LAN router.

### Safe Rollback

1. Set `gateway.enabled: false` and reload EasyProxy, or stop the container.
2. Confirm `GET /api/gateway/status` reports `applied: false` and
   `tun_ready: false`.
3. On the NAS, inspect `ip rule`, `ip -6 rule`, `ip route show table 100`,
   `ip -6 route show table 101`, and
   `nft list table inet easyproxy_gateway`; the EasyProxy entries must be gone.
4. Restore the client's previous default route/exit-node selection.

Never delete another application's nftables table or policy rule by hand.

### Capability Boundary

TUN mode handles IPv4/IPv6 TCP and UDP, including QUIC/HTTP3, and intercepts
trusted-client TCP/UDP port 53 when `dns_hijack` is enabled. In Fake-IP mode,
node endpoint and local suffix rules still take precedence. Remaining TUN
A/AAAA queries use Fake-IP; other known types (including PTR and MX) get an
immediate REFUSED response instead of timing out or falling through to the
remote resolver. This does not reject the gateway's internal address lookup
when connecting to a Fake-IP destination. Unknown private types stay on
Fake-IP rather than being forwarded. Fake-IP domain association is persisted under the EasyProxy
data directory. ICMP, ESP, GRE,
and other non-TCP/UDP protocols remain DIRECT/bypassed rather than externally
proxied. DoH/DoT are ordinary encrypted TUN flows; certificate-pinned clients
may not provide a recoverable domain, so IP/GeoIP/final rules still apply.

### Validation

Use `scripts/validate-transparent-gateway.ps1` for a read-only management API
check from Windows. Run `scripts/validate-transparent-gateway-linux.sh
--require-tun` on a disposable Linux/NAS host with the gateway configuration; it
checks TUN readiness, IPv4/IPv6 forwarding and policy routes, plus live nftables
TCP/UDP/DNS capture rules. `scripts/validate-tun-gateway-docker.py --build`
creates an isolated dual-stack topology and proves IPv4/IPv6 TCP, UDP, real QUIC,
Fake-IP DNS and SOCKS5 UDP ASSOCIATE. Client-side reachability must still be
tested from each actual LAN/overlay whose default route points at the NAS; the
host validator does not alter client routes.

<a id="claude-domain-route"></a>

## Claude 域名专享线路

该能力默认关闭（`claude_route.enabled: false`），按目标域名组而非本地进程或代理账号匹配。所有经过受覆盖 EasyProxy 入口访问匹配域名的客户端共享同一绑定策略：

```yaml
claude_route:
  enabled: true
  include_shared_dependencies: false
  node_tag: "<exact-approved-pool-member-tag>"
  node_fingerprint: "<sha256-of-exact-approved-node-uri>"
```

`node_tag` 必须是精确的池成员标签，`node_fingerprint` 为对应节点原始 URI 去除首尾空白后的 SHA-256（大小写不敏感十六进制，运行时统一归一化为小写）。缺失标签、非法摘要或运行时节点 URI 摘要不一致均严格失败关闭（Fail-Closed），不会回退到其他节点或 `DIRECT`。仓库示例与文档中不得写入真实节点 URI 或订阅凭据。

- **覆盖路径**：原生 HTTP/SOCKS 代理池入口、dispatch HTTP/CONNECT/SOCKS5 入口、原生透明网关 TUN（TCP 与 UDP）。策略优先于普通 `DIRECT` 规则、共享选路层级及单次请求节点提示；bootstrap detour 池不受影响。
- **默认域名组**：`api.anthropic.com`、`claude.ai`、`claude.com`、`platform.claude.com`、`sso.claude.com`、`mcp-proxy.anthropic.com`、`downloads.claude.ai`、`bridge.claudeusercontent.com`、`code.claude.com`、`assets-proxy.anthropic.com`，以及 `*.frame.claudeusercontent.com` 与 `*.claudemcpcontent.com` 子域名。
- **可选共享依赖组**（`include_shared_dependencies: true`）：将同一节点绑定扩展至 `storage.googleapis.com`、`registry.npmjs.org`、`github.com`、`raw.githubusercontent.com`、`http-intake.logs.us5.datadoghq.com`、`browser-intake-us5-datadoghq.com`、`formulae.brew.sh`。默认关闭，避免影响其他应用访问公共包仓与代码托管站点。
- **生效与边界**：这不是宿主机防火墙；绕过 EasyProxy 的直连流量、无域名的纯 IP 流量或加密主机名元数据不在覆盖范围内。变更 `claude_route` 字段参与代理池与 dispatcher 拓扑重建，通过标准配置重载生效。

<a id="protected-proxy-clients"></a>

## 受保护代理身份

`dispatch.Config.ProtectedClients` 提供按精确代理用户名绑定独立密码与固定 `NodeTag` 的编程接口能力：

- 拒绝携带用户名路由后缀（如 `+split`、`+pin-strict=...`）或空白节点绑定的受保护身份，请求头与用户名参数均无法覆盖绑定的 `NodeTag` 或切换为 `DIRECT`。
- 当监听入口配置了 `ProtectedClients` 时，HTTP/CONNECT 与 SOCKS5 均强制要求用户名密码鉴权（拒绝匿名请求及 SOCKS5 `NO AUTH` 协商），普通已鉴权账号保持既有分流策略。
- 绑定节点缺失、不可用或鉴权隔离时严格失败返回，不回退至其他代理节点。

<a id="geoip-data-sources"></a>

## GeoIP 数据来源与署名

### 可选官方 DB-IP Country Lite

- 来源：https://db-ip.com/db/download/ip-to-country-lite
- 2026-11 官方下载：https://download.db-ip.com/free/dbip-country-lite-2026-11.mmdb.gz
- 许可：Creative Commons Attribution 4.0 International，https://creativecommons.org/licenses/by/4.0/
- 数据作者：DB-IP，https://db-ip.com/
- 格式说明：https://db-ip.com/db/format/ip-to-country-lite/mmdb.html

免费数据降低覆盖与准确度、每月更新。生产国家策略只采用节点服务器地址的国家，不代表实测公网出口。
本项目不附带该数据库，不把第三方镜像的名称当作官方来源证明；操作者需从官方地址取得文件。
应用使用该数据须署名，显示或使用结果的 web 页面须含 DB-IP 回链。管理界面通用页脚提供
“IP Geolocation by DB-IP”和 CC BY 4.0 链接，注明仅配置 DB-IP 时适用。
数据库原内容未修改，仅解压 gzip。随部署数据保留本文件或等价 NOTICE。

### 部署校验边界

安装时校验下载文件哈希、格式和本项目 reader 的 IPv4/IPv6 查询结果；
样例查询只证明数据库记录可读取，不证明代理出口所在地。

不得把测试 MMDB 或仅含中国记录的第三方 Country.mmdb 用作全球国家策略数据库。
启用 GeoIP、指向下载文件和重载生产均须走单独确认与现有回滚步骤。
如果自动更新仍使用旧第三方默认地址，必须保持关闭，避免后来悄悄替换已确认数据来源。
