# EasyProxy 云套件 SBA 运维入口

本目录包含云套件的生命周期、部署、审计、受保护更新和恢复实现。
文档描述执行合同，不把源码存在、本地测试通过或历史成功回执当作当前线上健康证明。
旧阶段计划、任务编号、一次性恢复批准和测试流水账保留在 Git 历史，不作为新操作授权。

## 按操作查阅

- [生命周期与调度](lifecycle.md)：正式入口、五个常规生命周期动作、受限 repair、周期刷新和恢复边界。
- [协调与产物边界](integration-notes.md)：持久 writer、条件写和 UNKNOWN 停写。
- [数据迁移](migration.md)：加密备份、D1 数据保持、首次初始化。
- [ECH 发布](ech.md)、[Pages 发布](pages.md)：阶段职责、归属校验、单次写入。
- [Aggregator](aggregator.md)：生成、真实消费审计、晋级和受限同步。
- [工具链](toolchain.md)：固定依赖、TLS 与测试运行条件。
- [云端可用池](../docs/cloud-operations.md#cloud-usable-pool)：普通订阅、agg 与 connector 分工。

## 从本机通过 SpringBok 部署

在 EasyProxy 仓库根目录，用 Node.js 22 运行 SpringBok 的离线检查器（示例假设两个仓库同级）：

```sh
node ../SpringBok/pages/check-example.mjs .
```

检查器核对 manifest v3、deployment v2、秘密名称和入口文件，不执行应用，也不验证云权限。

获授权使用管理 API 时，在本机从受保护文件读取 `origin`、`ownerId`、`apiKey`，传给 SpringBok 的
`src/management-client.mjs` 中的 `openManagementClient`。管理密钥只用于控制面，不是 EasyProxy
应用秘密，不放入 `.sba`、GitHub Actions、命令行参数或日志。以下路径均相对 `/api/v1/admin`：

1. 更新前用 `GET /deployments/services` 定位原实例，再向 `POST /deployments/service-state` 传入
   `{instanceId, reconcile: false}`。核实仓库、实例、当前任务和 `canUpdate`，不要把实例 ID 当作父任务 ID。
2. 用 `POST /deployments/plan` 获取计划，保存 `taskId`，审阅固定 SHA、版本、资源和秘密引用。
   普通更新必须换 SHA 且版本严格递增。
3. 确认允许执行后，在计划的两分钟有效期内向 `POST /deployments/submit` 仅回传
   `taskId, draft, plan, expiresAt, confirmation`。响应丢失或状态未知时，先用原 `taskId` 查询
   `POST /deployments/state`，不要重发提交。

## 1.1.3 全量、1.1.4–1.1.5 差异与 1.1.6 恢复试点的启用顺序

这是候选合同，不是当前线上版本。`deploy` 和 `update` 必须由支持 `SBA_SDK`、检查点和制品计划的固定执行器发起。
先在非默认分支审查工作流与提交，保护精确 SHA 标签，再在该标签运行无部署秘密的 `sba-preflight.yml`。
可选 `source_sha` 只能确认标签的 SHA；历史诊断请用独立的本地 `preflight.py`。诊断 JSON 不证明制品成功，
必须另核成功首轮 run、原始 `edge.mjs` 和独立重建摘要，由 SpringBok 私有发布器写入专用制品桶。
未配置私有桶、预检策略和固定执行器前不要切换默认部署版本；不得用本地重编绕过缺失的计划。

`edge-code` 只包含静态程序。全量路径使用 SDK 已验字节；差异路径实读现有模块，并在共同 writer 内复核摘要。
旧版本标签与绑定仍由发布器核实，代码相同时仍需发布新版本元数据、读回并完成原有备份、迁移、审计和同步。
SDK 只包裹一次整套业务发布；`target-0` 不是其他资源或 writer 状态的证明。没有重新授权 1.1.2 的特定 `repair`。
未确认时查原任务、run、受保护日志与资源实况，不能按 `providerCode` 自动重试或放锁。

本仓保留独立实例 `sba-pilot-1224` 做真实部署与差异演练。它使用独立 D1、业务桶、环境、公开入口和秘密，
只做本次部署的采集、审计和同步，不加入周期刷新注册表、不写 GitHub 刷新秘密。注册表含该实例或在配置时变化则拒绝。
它的所有权标记额外含 `refreshEnabled: false`，旧刷新入口也会拒绝。不得对现有生产实例做中断演练。

1.1.4 保持 1.1.3 的模块字节与 ABI，重新执行精确提交预检与独立审批。更新计划须显式列出 `skip: ["edge-code"]`，
且执行端记录 `rebind-and-refresh` 前后检查点并读回四项业务检查；只有一个新版本号不能证明差异命中。

1.1.5 在排队期未确认运行身份，未请求取消，作为另一轮差异更新处理。1.1.6 仅在隔离实例演练调度中断：
确认上一版本独验成功，新提交重新预检、审批。只取消匹配原任务与摘要的排队运行；
确认运行已取消且未领取许可、无写入检查点与结果后，用 `restart-plan` / `restart-submit` 重启原任务并独立验证。
已领取许可或写后回执丢失不适用此流程，不得据此推断部分写入能自动恢复。

离线联测：将 `SPRINGBOK_SDK_PATH` 设为已审核的 SpringBok `sdk/application.mjs` 的本机绝对路径，
执行 `node --test .sba/tests/sdk-suite.test.mjs`；未配置时跨仓用例会跳过。另运行 `.sba/tests` 下 Python 测试。

## 1.2.0 业务刷新与生产准入

见 [业务阶段、复用与写后核验](aggregator.md#业务阶段与差异刷新)。这是源码合同，不是已上线声明。
`refresh-reused` 与 SDK 的 `skip: ["edge-code"]` 相互独立；版本变化不借用旧版审计或绕过迁移。

1. 先确认同一生产实例、现网 SHA、上次成功回执与独验、R2 writer 空闲、无并发调度或外部编辑，
   对照 GitHub environment ID、仓库 ID、owner、配置、七项资源摘要、仅 main 的部署规则和两个刷新工作流。
   核对七个刷新秘密的**名称和实际归属**；另核 GitHub/Cloudflare 连接、R2 桶权限、管理凭据、
   备份口令及有效期。不能从名称或旧成功记录推断权限，不复制试点 token，不向试点开放周期写入。
2. 用获批提交进行隔离实例升级、独立验收和异常演练。生产前先让默认分支包含同一套调度和预检入口，
   为生产环境单独绑定审核过的私有核验器目标、最小只读凭据和 `SBA_PREFLIGHT_POLICY` 精确范围。
   用受保护的准确 SHA 进行无秘密预检、独立重建比对与私有制品审批，禁止复用试点 SHA 的批准。
3. 在两个自然调度窗口外只提交同实例 `update`，核版本、资源未变、备份、业务检查与耗时，另做
   `verify`。观察两条自然调度，核 stable/immutable 一致、缓存不可公开、MiSub 清单和 writer 空闲。
   任何 UNKNOWN 先查原任务、锁与证据；不另发整套 update 来试探。
4. 本版本不声明跨任务 `recover`。只有同一 bootstrap 仍存活、原执行子进程已退出且未留下结果，
   才可能只读确认最终提交。执行器整体退出、部分发布或旧任务接管仍需独立的私有 `/inspect`、
   `/transfer`、旧执行器终止证据和获批的恢复动作；`/modules` 或 Worker 标签不构成接管授权。

## 不变的操作边界

- 固定批准源码与 gitlink，构建与状态放在源码外，不使用未提交工作树冒充发布版本。
- 秘密只从声明的受保护入口取得，不写入公开配置、日志或回执。
- update、refresh 与受限恢复必须遵守共同 writer；UNKNOWN 不自动重试、回滚或清锁。
- 恢复入口与准确父任务、版本和证据绑定，历史批准不能复用于当前操作。
- 独立 verify、业务代理消费与部署回执是不同证据，按真实结果分别记录。
- 本文不授权云写入、删除、发布或收费；保留实际数据备份和原始失败证据。

## 1.2.1：跨任务终态确认

仅对具备完整证明的 `update` 开放 `recover`。原运行结束、进入写检查点且业务锁已提交为空闲后，私有核验器复读控制对象、稳定清单、审计清理、应用证明和 Worker，按原实例与精确资源清单授予一次性确认权。确认任务只复核，不进入部署路径。业务锁仍被持有、只有部分发布、缺失证明、已刷新或证据变化都拒绝。不支持自动放锁或回滚。

`deployment-result` 用不发给周期任务的部署秘密分域签名，绑定原任务、检查、版本、库存、终态 revision 摘要及完整业务证明。确认权只允许首次创建 `confirmation-owner`，应用复算原证据、再次核验订阅及 MiSub 实况后以只创建方式写 `confirmation-closed`；两者不可覆盖。中断后先查原任务、这两项和业务锁，不重派。资源版本是同一套件提交证据与各资源身份的组合摘要，不是各提供方独立修订号。未核验终态不可按成功处理。
