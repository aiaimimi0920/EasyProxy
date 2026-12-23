# EasyProxy 架构与配置来源

## 适用范围

解释运行进程如何取得配置、组成节点池以及处理远端来源故障。只使用本地节点时不需要部署云端组件。

## 目录

- [从进程到请求](#architecture)
- [部署拓扑与发布清单](#topology)
- [来源合并、刷新与回退](#unified-source-architecture)

<a id="architecture"></a>

## 从进程到请求

| 数据 | 由谁读取或维护 | 不负责什么 |
| --- | --- | --- |
| `topology.yaml` | `tools/easyproxyctl`、宿主机和云端部署脚本；密钥字段引用环境变量名 | 不在每次代理请求时解析，不替代服务 YAML |
| 服务 YAML | `easy_proxies -config`、管理 API；容器内通常是 `/var/lib/easyproxy/config/config.yaml` | 模板只用于初始化；另配 bootstrap 时注意 [后台同步](deployment.md#service-base-config-distribution) 也可能写入 |
| SQLite | 服务按 `database_path` 打开，保存手动节点等本地状态 | 不是可直接提交的配置模板 |
| 远端 Manifest 与订阅 | 订阅管理器在运行时获取并构造候选节点 | 不把远端来源登记为手动节点 |
| 实时状态 | 分流器、代理池与监控器维护健康、连接、选择和会话信息 | 配置保存成功不代表新监听已绑定或健康检查已通过 |

[应用入口](../service/base/internal/app/app.go) 负责组装本地存储、管理服务、代理运行时与刷新任务。读代码时按以下问题定位：

1. **运行的是哪份配置？** 先查启动参数或实际挂载。相对数据路径以配置文件目录为基准。参见 [配置选择](../service/base/README.md) 和 [容器初始化](../deploy/service/base/README.md)。
2. **有哪些节点？** [配置加载](../service/base/internal/config/) 处理内联节点、文件与订阅；订阅列表非空时不再读取 `nodes_file`。本地手动节点和远端来源的生命周期不同。重新加载本地配置不等于重新下载订阅。
3. **谁接收连接？** [入口判定](../service/base/internal/config/dispatch.go) 和 [构建器](../service/base/internal/builder/builder.go) 决定普通池、独立端口与分流器的关系。分流先判断目标走 DIRECT 还是 PROXY，只有后者需要 [从池中选节点](../service/base/internal/outbound/pool/)。地区是筛选条件，不为每个国家另开监听。
4. **哪个状态可信？** `/api/nodes/config` 是配置视图，`/api/nodes` 是运行快照，`/api/routing/status` 中的 `dispatcher_ready` 表示分流器就绪。未启用分流器时应直接检查普通代理入口。重载候选失败可回滚，完整重载可能中断已有代理连接，见 [路由与重载](routing.md#smart-routing)。

<a id="topology"></a>

## 部署拓扑与发布清单

从仓库根目录执行下列只读命令，前者验证示例，后者预览资源名称。真实部署使用自己的 `topology.yaml`。

```sh
go -C tools/easyproxyctl run ./cmd/easyproxyctl topology validate --file ../../topology.example.yaml
go -C tools/easyproxyctl run ./cmd/easyproxyctl topology names --file ../../topology.example.yaml
```

资源名称从 `deployment_name` 派生或由拓扑显式指定。Bootstrap 可以创建缺失资源；更新应匹配已有资源身份，不能在找不到原数据库或存储桶时悄悄创建替代品。恢复和令牌轮换使用各自的 [受保护流程](cloud-operations.md)。

**部署清单和节点 Manifest 是两种文件。** `easyproxyctl manifest build` 记录启用的组件、提交、资源 ID、镜像摘要、拓扑哈希和校验信息，不打包解析后的密钥。示例中的 ID、镜像和摘要必须替换为真实部署结果：

```powershell
go -C tools/easyproxyctl run ./cmd/easyproxyctl manifest build `
  --topology ../../topology.yaml `
  --repo-root ../.. `
  --resource-id d1=<database-id> `
  --image easyproxy=ghcr.io/<owner>/<image>@sha256:<digest> `
  --output ../../deployment-manifest.json
```

<a id="unified-source-architecture"></a>

## 来源合并、刷新与回退

MiSub 按 Profile 提供来源列表。Aggregator 可以发布另一个订阅地址，供本机在 Manifest 失败时使用；它不是必经中间层。回退地址配置在本机的 `source_sync.fallback_subscriptions`，不能只保存在故障时无法访问的 MiSub 中。

### 一轮同步会使用哪些来源？

[来源快照](../service/base/internal/subscription/source_snapshot.go) 先收集本地来源，再根据本轮请求结果选择分支。下表说的是来源，不是最终通过健康检查的节点数。

| 条件 | 本轮输入 |
| --- | --- |
| `source_sync.enabled` 关闭或 `manifest_url` 为空 | 仅本地；不激活回退订阅 |
| Manifest 成功 | 本地 + 远端已启用且输入非空的来源；不追加回退订阅 |
| Manifest 失败 | 本地 + 配置的回退订阅；状态仍报告失败 |
| 失败且没有本地或回退来源可替换 | 维持已发布节点和对应连接器进程，避免故障清空旧池 |

成功返回空列表与请求失败不同。远端恢复后会退出回退分支，成功的清单可以正常移除不再需要的连接器。

- 本地连接器必须启用且不是 `template_only`。已知 `kind` 优先，未知类型再根据输入推断，不靠展示名判断。HTTP(S) 既可能是订阅也可能是代理，建议明确指定 `subscription` 或 `proxy_uri`。
- [来源去重](../service/base/internal/subscription/sources.go) 对普通来源使用归一化的 `(kind, input)`；`connector` 还纳入选项的 JSON 指纹。同一服务地址、不同连接参数不能只凭 URL 合并。
- `subscription_refresh` 和 `source_sync` 默认都关闭，默认周期分别为 `24h` 和 `1h`。[调度器](../service/base/internal/subscription/manager_scheduler.go) 在启用且有对应来源的订阅刷新和来源同步之间选择较短周期。本地活动连接器也能触发调度；没有指定可用周期时回到 `1h`。不要把连接器启动超时、单次请求预算和刷新间隔当成同一个参数。

### MiSub Manifest v1

使用 `GET /api/manifest/:profileId` 和 `Authorization: Bearer <MANIFEST_TOKEN>` 获取机器清单。Profile 可使用存储 ID 或 `customId`；普通订阅入口 `/sub` 不替代这份清单。响应示例：

```json
{
  "success": true,
  "version": "v1",
  "generated_at": "2026-03-24T00:00:00.000Z",
  "profile": {
    "id": "profile-id",
    "customId": "custom-profile",
    "name": "Default"
  },
  "sources": [
    {
      "id": "source-1",
      "kind": "subscription",
      "name": "shared-subscription",
      "enabled": true,
      "group": "",
      "notes": "",
      "input": "https://example.com/sub",
      "options": {}
    }
  ]
}
```

消费者要求 HTTP 200 和 `success: true`，读取响应体时使用 2 MiB 的限制；示例中的 `version` 不等于客户端强制版本协商。清单可能含上游凭据，不能当作公开部署清单发布。

### 超时、重试与脱敏

`source_sync.request_timeout` 默认 `15s`，覆盖请求、读响应体、退避和重试。总预算至少 `30s` 时，第一次 GET 给后续尝试留出 `15s`，包括响应头已到但正文停滞的情况。**仅超时且仍有预算时才重试**，最多额外两次，退避 `1s`、`2s`。HTTP 状态异常、无效响应和主动取消不会因此重试。重试警告记录尝试耗时和失败阶段；Manifest I/O 错误在日志与刷新 `last_error` 中不保留 URL 或原始错误文本。

### 连接器与独立引导池

`options.connector_type` 和 `options.connector_config` 描述连接方式。`ech_worker` 在本机管理客户端进程，远端 Worker 另行部署。`zenproxy_client` 使用 `input` 指向服务地址或获取端点，按配置向 `/api/client/fetch` 请求出站，转换为本轮节点；其 `api_key` 不应出现在样例或日志中。

如果某来源必须经已有代理连接，在 `pool.detour_source_refs` 指定完整来源引用，例如 `manifest:conn_zenproxy_primary`。匹配的 HTTP 代理仍直接拨号，匹配的其他节点通过 `proxy-bootstrap`。引导池排除该来源的全部节点（包括 HTTP），防止递归。存在需绕行的节点却没有独立引导成员时，构建候选失败。未配置时不自动按名称或临时健康状况改写链路。
