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

## 不变的操作边界

- 固定批准源码与 gitlink，构建与状态放在源码外，不使用未提交工作树冒充发布版本。
- 秘密只从声明的受保护入口取得，不写入公开配置、日志或回执。
- update、refresh 与受限恢复必须遵守共同 writer；UNKNOWN 不自动重试、回滚或清锁。
- 恢复入口与准确父任务、版本和证据绑定，历史批准不能复用于当前操作。
- 独立 verify、业务代理消费与部署回执是不同证据，按真实结果分别记录。
- 本文不授权云写入、删除、发布或收费；保留实际数据备份和原始失败证据。
