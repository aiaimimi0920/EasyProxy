# Aggregator 生成、审计与发布

## 已实现路径

1. `aggregator_build.py` 检查批准根及准确 Aggregator gitlink，在源码外全新目录复制运行。
   所有 storage item 改为固定文件名与绝对本地目录；不继承 R2、Cloudflare、GitHub、MiSub
   管理凭据、代理或 Python 注入变量。仅 materializer 单独取得批准的种子凭据，日志私有。
   显式空 `.env`、关闭 update/remark、拒绝注册域名和 scripts/repositories/pages 插件。
   保留批准的公开采集频道，不以永久关闭采集来冒充迁移功能等价。
2. 原 upstream `PushToLocal` 生成 Clash/sing-box/mixed 与私有来源缓存 crawledsubs；V2Ray 调用根仓
   已有纯转换，不进入其 R2 main。原始 crawledproxies 不发布，不修改任何独立 upstream。
3. `publish_candidate` 取得共同许可与持久单次阶段标记后，create-only 上传准确 operation
   的候选；每个对象完整 S3 回读。公开产物另核 ECH 出口正文，私有缓存只确认该出口拒绝读取。
4. `aggregator_audit.py` 调用批准根的真实 EasyProxy 消费审计，将 operation、全部候选
   SHA-256、准确 gitlink、固定 image ID/source/platform 和审计正文绑定。promotion 要求
   同一候选 Clash URL、成功消费探针、已确认容器清理，以及 operation/digest/gitlink
   全部一致，不能借用别的运行或 URL 的审计结果；消费阶段禁止隐式 build/pull。
5. `promote_candidate` 先检查原 stable 的版本、全部 immutable bytes/hash/size，遇漂移
   不自动修复。保留节点/来源最低值与原有 60%/80% 跌幅门；写新 immutable release、旧
   LKG，再条件更新 canonical stable，最后写 stable manifest。旧 release 从不覆盖或删除。

`artifact_store.py` 复用 `S3Store._put_once` 的固定 HTTPS endpoint、显式凭据与 SDK
单发送栅栏；新对象 `If-None-Match: *`、更新 `If-Match: 原 ETag`。JSON/YAML/文本元数据
明确传递；没有 `upload_fileobj`、写重试、重定向、删除、自动 rollback 或解锁。

**多对象 canonical 更新不是原子事务。** 发生中断时可能已有部分 stable bytes 改变而
manifest 仍旧，必须报告 UNKNOWN 并保留 writer，后续不得重放或把负读取当恢复授权。

周期刷新支持受限的前晋级失败终止分支：候选发布失败，或审计失败但其进程组
已确认终止、准确审计容器已确认不存在时，当前进程可先 create-only 保存 `refresh-aborted`
失败证据，再以原 Permit/ETag 条件写结束本次刷新。只允许 candidate/audit 阶段，保留所有
候选和历史证据，不改变 active、stable 或 MiSub，不将失败报告为成功。审计终止/清理未知、
已尝试 promotion、归属漂移或终止记录/CAS 未知仍保留阻断；不新增跨任务抢锁或自动重放。
只读消费者应以 manifest 指向的 immutable release 及其摘要为一致性依据。

调度日志中的 `EASYPROXY_SBA_AUDIT_<分类>_UNKNOWN` 只定位失败环节，例如 `CANDIDATE_READBACK`
指候选回读，`PROCESS_EXIT` 指子进程非零退出且无法细分，`PROCESS_TIMEOUT` 指等待超时；`TERMINATION` 或
`CLEANUP` 表示不能确认终止或清理。旧版或无法安全分类的错误仍为 `EASYPROXY_SBA_AUDIT_UNKNOWN`。
子进程非零退出且已确认终止和容器不存在时，若失败摘要与本次审计 ID、镜像及容器名匹配，
`EXIT_START` 表示容器启动步骤失败，`EXIT_EARLY_STOP` 表示管理接口就绪前确认容器已退出；
`EXIT_MANAGEMENT`、`EXIT_DISCOVERY`、`EXIT_DIRECT`、`EXIT_POOL`、`EXIT_LEASE` 等标明其余退出阶段。
固定镜像审计的节点监听起点为容器内 `12000`，避开常见出站临时端口范围，宿主仍只映射管理和池端口。
它们不是节点质量结论；`EXIT_CLEANUP` 仅表示子进程在清理阶段失败，区别于最终清理状态未知。
错误码不是当前 writer 的状态，也不授权重试；仍须核对协调记录。不会公开审计日志、订阅 URL 或响应正文。

## 节点质量与 Guest 验证时效

Aggregator 和 Guest 发布审计启用 `--confirm-unproven`。初检已完成且 `available` 和
`effective_available` 都为真的节点，仍须通过本轮独立端口直连。其余候选首次直连成功后，
须在同一截止时间内再次成功；第二次优先换探测目标，允许回退，不要求所有目标都通。
不放宽黑名单、上游认证失败、租约实测和发布跌幅门禁。云端通过不保证 NAS 本地可达。

NAS 对受管 `proxy_runtime_node_*` 的直连 IPv4 VMess、VLESS、Shadowsocks 节点，若前两个
探测目标都在拨同一个配置端点时发生 TCP 超时，本轮即按超时失败，不再切换目标重复拨号。
可从 `upstream TCP dial timed out twice` 区分这类失败。域名、绕行、握手、目标响应错误及无法
确定拨号端点的超时不适用。连续多轮确认后仅在本机[分级暂缓复测](../docs/routing.md#selection-diagnostics)，
不据此删除云端节点，也不向云端发送节点标识或错误。

### Guest 重新审计

[URnetwork 的托管代理政策](https://ur.io/docs/api/network) 自 2026-12-26 22:00 UTC 起不再
允许新匿名网络创建托管代理，HTTP 200 也可能带 `error.reason=proxy_pro_required`。
刷新任务只审核已授权、已签发的代理，不再注册账户或申请新代理。

1. 在每个已登记的 GitHub Environment 中设置 Secret `EASYPROXY_GUEST_CONFIGS`，内容是
   1–100 项 JSON 数组。每项只填一个 `https_proxy_url`（签名子域名的 HTTPS 地址，不带登录信息、
   路径或查询参数）或 `wg_config`（单 Peer WireGuard INI，换行按 JSON 转义）。可加两字母
   `country_code` 和布尔 `strong_privacy`。配置含密钥，不提交仓库、不粘贴到日志或手动任务参数。
2. 按实际授权容量设置 `EASYPROXY_GUEST_STD_TARGET` 和 `EASYPROXY_GUEST_WG_TARGET` 变量，
   两者默认各 25，可单项为 0，总数 1–100。普通 Pro 同时最多 20 个，不能直接套用默认值。
   先手动指定对应目标运行并核对 manifest。成功同步按新清单替换旧受管 Guest，降低目标或手动
   允许部分发布可能缩小旧池。不会将 WG 缺额换成 HTTPS；零入选绝不覆盖旧池。
3. 确认所有环境均已配置后设置仓库变量 `EASYPROXY_GUEST_REFRESH_ENABLED=true`，启用每 3 小时
   的定时任务。未启用时跳过，不占用 Aggregator 的并发组；已启用但缺 Secret 时在构建前报错。

`guest-inventory` 记录筛选后的数量，`guest-audit` 记录轮次和送审数量，`guest-replenishment`
记录淘汰与入选数量。`no_candidates` 表示没有候选送审，`audit_rejected` 表示送审后零入选。
生产 MiSub manifest 只下发验证未满 24 小时、输入与探测记录一致的受管 Guest。
`last_probe_at` 取本轮开始的 UTC 时间，写入重试不续期；旧摘要、非法或未来时间均不算有效证据。
24 小时是八个计划刷新周期，不是供应商凭据的有效期。过滤不删除 D1 行或修改手工开关；
重新审计写入后恢复下发。NAS 在下次成功同步并应用后生效，失败保留旧池的语义不变。

## 业务阶段与差异刷新

1.2.0 的正常部署和升级在成功检查中报告 `durationMs`；周期任务从独立的 `refresh.metrics` 读取
白名单数字，输出 `EASYPROXY_SBA_METRICS`。没有执行的阶段不报零毫秒；失败仅转发可确认的计时。

| 检查 | 计时范围 |
| --- | --- |
| `refresh-collect` | 注册源读取、下载和上游 `process.py`（含上游内部渲染） |
| `refresh-nodes` | 审计子进程中节点发现与直连可用性检测的累计时间 |
| `refresh-audit` | 整体消费审计扣除上述节点检测，含容器、兼容探针和清理 |
| `refresh-subscriptions` | 本仓输出读取、来源归属、格式转换和校验 |
| `refresh-r2` | candidate 与 promotion，含快照、稳定清单和读回 |
| `refresh-misub` | 受管同步及其实况验收 |

各阶段不等于端到端时间；工具准备、镜像构建、独验、提交等另计。`refresh-live-check` 是复用判定耗时。
只在同版本 `refresh` 尝试复用：照常采集、转换和构建，核批准版本、资源、配置、注册源、七项凭据、
运行时二进制/基础镜像/平台和全部五份候选内容。私有 `business-result` 仅留带密钥摘要等证据，
从生成开始计 900 秒，命中不续期。正常六小时调度仍重新检测，短时重复刷新才有可能命中。

还须重读审计证据、七份 R2 stable 与 immutable、清单 ETag/摘要、公开版本与缓存隔离、MiSub 双快照、
settings、有效清单与配额，并确认首尾空闲 revision 和 ETag 不变。命中才报 `refresh-reused=1`，
不领 writer、不写候选、不重复审计或保存。旧版无证明、输入变化、过期则走完整流程；归属冲突、
不可信证据、读取错误和无法确认的现场状态不当成命中。

## MiSub 受限管理同步

`misub_sync.py` 复用同一候选和真实审计校验，读取无迁移/Cron 副作用的 backup export 与
settings，在双快照及 Permit 所有权检查后只发一次受限保存。响应不明不重试，不能独立确认则保留 writer。
profile 无变化时仍显式绑定已有 aggregator-global，第二次 refresh 不会因空 diff 误拒绝。

新增 Pages app-owned `/api/sba/managed-sync`，复用原登录 Cookie、同 Origin 和准确
sourceSha 校验，仅允许 `proxy_runtime_node_<n>` / `conn_ech_workers_pref_<n>` 及唯一
aggregator-global profile。沿用原 D1 行格式和缓存失效逻辑，避免原保存 handler 即使面对 disabled
订阅也会重探测全部旧来源的副作用。请求逐 chunk 限制 16 MiB，超限取消而非全量读取后拒绝。

保留未管理节点、未改 profile、自定义字段、可见性、到期值及非管理 connector。Python 的
settings 证据是 sanitized export，不宣称读取了原始 settings 全表；实际 workerd 测试另行
对比原表和完整用户行。受管与访客同步都在单个 D1 `batch` 中复核两张表的行数、ID 和原始数据，
分组写入节点及 profile；任一语句失败整批回滚。不能从 HTTP 失败推断已经回滚，也不自动重发或解锁。
历史非数字管理 ID 不取得本次删除权限。

## 仅核验、不重放的写后边界

- 仅正常部署、升级和受管刷新显式启用。最终 stable 清单回执丢失时，必须仍持同一 Permit/ETag，
  新清单与本次编码逐字节一致、ETag 不等于旧值、整套发布和公开清单回读通过，才进入同步。
- MiSub 仅在传输中断时复核，要求本 operation 的新 `last_probe_at`、完整保留校验、有效清单、
  一致的两次写后快照和原 R2 发布。拒绝、重定向、部分写和漂移不视为成功。最终 CAS 丢回执则
  只接受本次预定的随机 revision 和完整终态。分别标记 `refresh-{r2,misub,commit}-reconciled`。
- SDK 子进程异常退出且未产生结果时，原 bootstrap 在剩余预算内至多启动一次 `confirmed_result.py`。
  它没有业务写入分支：仅凭本次临时随机密钥、任务/动作/版本、预定空闲状态摘要、已验证的私有证明，
  再独立复核 R2、公开服务和 MiSub，全部一致才补 `refresh-result-reconciled`。不能取代迁移、接管
  writer、覆盖已有 UNKNOWN、跨任务恢复或在超时后重启。任何证据不足仍为 UNKNOWN。
