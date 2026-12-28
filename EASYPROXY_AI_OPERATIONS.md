# EasyProxy 运维速查

先记录目标实例、版本或镜像摘要、启动参数、实际挂载和本次允许的操作。本文给出判断顺序，不代表任何一台主机当前已部署、可访问或获准修改。[历史回执](docs/deployment-records.md) 只能证明记录当时的结果。

## 先做只读检查

1. **找对进程。** 直接运行看 `-config`；容器看 `/var/lib/easyproxy/config/config.yaml` 对应的宿主机文件。不要根据目录名、`topology.yaml` 或模板推断在线设置。使用 bootstrap 时还要查后台同步是否开启。参见 [容器配置](deploy/service/base/README.md)。
2. **确认认证。** 在管理地址请求 `GET /api/auth`，按返回要求登录。代理端口、管理端口和远端 Manifest 是三种不同的访问目标，认证头不可互换。
3. **区分三种状态。** 配置节点不一定在运行，运行节点不一定可用，可用节点不一定满足本次请求的硬性筛选。记录数量、最近失败阶段和时间，不复制完整节点或订阅内容。
4. **验证数据面。** 从预期客户端经指定入口发一次有超时的请求，检查目标响应、策略与流量计数。确认请求没有被 `NO_PROXY` 或直连规则绕开。管理页 HTTP 200 不能代替这个步骤。

### 接口导航

下表列出管理地址上的常用读取路径。实现见 [路由注册](service/base/internal/monitor/server.go) 和 [设备路由](service/base/internal/monitor/local_server.go)。

| 要判断的问题 | GET 路径 | 判断依据 |
| --- | --- | --- |
| 本地设置是否正确 | `/api/settings`、`/api/nodes/config`、`/api/connectors/config` | 与真正挂载的配置和手动节点对照；不要把凭据的隐藏值当成空密码 |
| 节点是否已可用 | `/api/nodes`、`/api/nodes?only_available=1` | 核对总数和 `available_nodes`；`prefer_available=1` 只排序，不排除故障节点 |
| 为什么会选点失败 | `/api/debug/summary`、`/api/routing/status`、`/api/routing/config` | 先看协议可用数与 `connection_diagnostics`，再查决策与 `dispatcher_ready`。需要逐节点明细时才取 `/api/debug`，见 [失败分类](docs/routing.md#selection-diagnostics) |
| 订阅是否真的刷新 | `/api/subscription/status`、`/api/source-sync/status`、`/api/source-sync/source-health` | 检查最近结果、错误、实际来源；[回退](docs/architecture.md#unified-source-architecture) 不等于远端已恢复 |
| 设备命中哪份策略 | `/api/local-server/status`、`/api/local-server/config`、`/api/local-server/profiles/shared`、`/api/local-server/devices`、`/api/local-server/ip-mappings` | 显式设备、地址映射、共享回退依次核对；共享开关不等于分流器开关 |
| 是否为网关流量 | `/api/gateway/status` | 另核 TUN、DNS、路由和实际客户端路径，见 [网关回滚](docs/routing.md#transparent-gateway) |
| 哪些候选排名靠前 | `/api/best-proxy?top=5` | 可用性评分降序、有效延迟升序、活动连接数升序。无候选返回 404。多端口未开放时不能直接使用 `proxy_url` |

`/api/nodes/traffic/stream` 是持续流，客户端退出时主动取消。`/api/export` 的内容可能包含可直接使用的凭据，不属于可公开的诊断输出。

### 认证和错误

- `POST /api/auth` 用于登录。受保护的管理路由接受 `session_token` Cookie 或 Bearer 会话；[服务间认证](service/base/internal/monitor/server_auth.go) 还支持管理密码或 Bearer 密码，有统一用户名时可用 Basic。代理端的 `Proxy-Authorization` 不能代替管理认证。
- 管理接口 `401` 先检查凭据代次和会话；上游 CONNECT `407` 是上游代理认证问题，不要因此轮换控制台密码。
- `409` 先读响应：可能是配置版本冲突，也可能正在重载。等待当前操作结束，重读并比较后再决定是否写入。
- `503 INITIAL_PROXY_PROBE_PENDING` 表示首次探测未完成。只对安全读取做有界退避，不把超时的写请求当成一定失败后重新发送。
- 不记录 Cookie、认证头、密码、令牌、导入码、原始 URL、代理 URI、租约凭据或未脱敏的请求体。管理地址和传输安全见 [本地访问控制](docs/security.md#local-auth)。

## 只有确认需要变更时才执行

| 操作 | 请求 | 完成判据 |
| --- | --- | --- |
| 重新探测 | `POST /api/nodes/probe-all` | 核对后续探测时间和健康结果，不把它当成下载订阅 |
| 刷新来源 | `POST /api/subscription/refresh` | 检查刷新状态、来源错误、节点变化和转发；不要反复叠加刷新 |
| 重载配置 | `POST /api/reload` | 核对新监听、运行快照和回滚日志；重载可能中断代理连接，不等于远程刷新 |
| 修改设备策略 | [Local Server API](docs/local-server.md#local-server) | 传入当前版本，重读确认；凭据轮换后验证旧会话失效 |
| 生成本地 ECH 变体 | `POST /api/connectors/config/:name/preferred-ips/refresh` | 核对新连接器、进程和流量；不等于向 MiSub 写入 |

写操作前确认目标、备份与回滚路径。收到 `need_reload` 时以具体接口响应为准，不把保存成功当成运行时已应用。修改或导入配置、触发维护、签出租约及云端恢复都不是只读检查。

## 租约兼容接口

这些接口在**管理地址**上，路径没有 `/api` 前缀。它们不接收浏览器代理流量。见 [处理器](service/base/internal/monitor/proxy_service_compat_handlers.go)。

- `GET /proxy/catalog`、`GET /proxy/snapshot`、`GET /proxy/leases/{id}`：读取目录、快照和单笔租约，返回值按敏感数据处理。
- `POST /proxy/leases/plan` 选择候选，`POST /proxy/leases/checkout` 才签出租约。结果不明确先核对快照，避免重复签出。
- `POST /proxy/leases/report` 上报使用结果，`POST /proxy/leases/{id}/release` 释放租约。`POST /proxy/maintenance/run` 是维护操作，不能用作连通性探针。

## 部署和交接

[宿主机与原生安装](docs/deployment.md) · [NAS](deploy/nas/README.md) · [云资源与恢复](docs/cloud-operations.md) · [发布验收](docs/release.md#release-checklist)

交接时分别列出源码验证、镜像验证、实际实例、真实客户端这四层证据，注明仍未确认的部分。不要从历史版本、默认端口或容器的 `running` 状态推断当前转发成功。
