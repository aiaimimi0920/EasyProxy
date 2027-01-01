# EasyProxy 凭据、权限与 GitHub 配置

## 适用范围

先区分服务本地认证、部署环境变量和远端资源权限。只运行本机服务不需要 GitHub 或 Cloudflare 凭据。

## 目录

- [本地访问控制](#local-auth)
- [GitHub 变量与凭据](#github-secrets)
- [凭据与权限边界](#secrets-and-permissions)

<a id="local-auth"></a>

## 本地访问控制

- `management` 默认监听 `127.0.0.1:29888`。密码为空时受保护接口也会直接放行，因此启用管理服务并绑定非回环地址必须设置密码。回环地址也不要通过反向代理无认证地转发出去。
- 普通模式的管理认证不能保护代理端口。按使用的入口分别配置 `listener`、`multi_port` 认证和防火墙。在容器中还要限制宿主机发布地址、同网段容器和外部网络访问。
- [Local Server](local-server.md#local-server) 共用代理与管理凭据。设备标识用于选择策略，不是额外的权限隔离；只向可信设备分发。轮换后重新登录，勿记录旧密码、新密码或会话。
- [认证代码](../service/base/internal/monitor/server_auth.go) 支持管理会话和服务间密码认证。内网 HTTP 不会自动加密，跨不可信网络必须保护传输。日志分享前检查订阅 URL、节点 URI、请求头、导入码和配置快照，不要只替换 `password` 字段。

<a id="github-secrets"></a>

## GitHub Variables And Secrets

The tracked topology contains environment variable names only. Ordinary deploy
workflows read credentials from Actions repository secrets and non-sensitive
identifiers from repository variables. Production restore and ECH rotation use
separately protected GitHub Environments. Pull-request validation receives no
production secrets.

### Core matrix

| Name | GitHub location | Purpose |
| --- | --- | --- |
| `CLOUDFLARE_ACCOUNT_ID` | Repository variable | Select one exact Cloudflare account. |
| `CLOUDFLARE_ZONE_ID` | Repository variable, optional | Select the custom-domain DNS zone. |
| `CLOUDFLARE_API_TOKEN` | Repository secret | Deploy Pages, D1, and Workers. |
| `CLOUDFLARE_DNS_TOKEN` | Repository secret, optional | Edit DNS only in the selected zone. |
| `MISUB_ADMIN_PASSWORD` | Repository secret | MiSub administrator authentication. |
| `MISUB_COOKIE_SECRET` | Repository secret | Stable MiSub session signing. |
| `MISUB_MANIFEST_TOKEN` | Repository secret | Machine manifest authentication. |
| `MISUB_CRON_SECRET` | Repository secret | MiSub cron endpoint authentication. |
| `EASYPROXY_BACKUP_PASSPHRASE` | Repository secret | Encrypt and decrypt MiSub recovery archives. |
| `ECH_TOKEN` | Repository secret | ECH Worker and local connector authentication. |
| `ECH_TOKEN_NEXT` | `easyproxy-ech-rotation` Environment secret | Rotation candidate; unused by ordinary deployment. |
| `EASYPROXY_REPOSITORY_ADMIN_TOKEN` | `easyproxy-ech-rotation` Environment secret | Fine-grained repository Secrets write token used to persist a completed rotation. |
| `EASYPROXY_MANAGEMENT_PASSWORD` | `easyproxy-ech-rotation` Environment secret | Dedicated EasyProxy rotation-validator authentication. |
| `R2_ACCESS_KEY_ID` | Repository secret | R2 artifact/state access key ID. |
| `R2_SECRET_ACCESS_KEY` | Repository secret | R2 artifact/state secret key. |

Use a least-privilege API token; the workflows do not accept a Global API Key.
Separate DNS permissions from deployment permissions. Forks do not inherit settings from the source
repository; every operator must configure their own variables, secrets, and
protected environments.

The ordinary Cloudflare workflows are not bound to a GitHub Environment, so
their secrets must be repository secrets. Only the rows explicitly naming
`easyproxy-misub-restore` or `easyproxy-ech-rotation` belong to those protected
environments.

### Workflow behavior

#### Validate

`.github/workflows/validate.yml` calls
`.github/workflows/reusable-validate.yml`. It requires only `contents: read` and
must remain secret-free.

#### GHCR publication

`.github/workflows/publish-ghcr-images.yml` uses the job-scoped `GITHUB_TOKEN`
to publish images into the current repository owner. Runtime E2E validation,
when enabled, reads the runtime-only secret
`EASYPROXY_RUNTIME_CONFIG_YAML_B64`; this value is not a topology document and
must not be committed.

For an endpoint migration, `EASYPROXY_RUNTIME_ENDPOINTS` is an optional
repository Actions secret: a JSON object with `manifest`, `worker`
and `subscription` HTTPS URLs. Optional `detour_source_refs` must match the
new installation's routing requirements. Omit to retain existing refs; use
`[]` only for a verified installation without detours. Only use verified destinations under the
operator's control; they receive the existing runtime credentials. No tokens,
userinfo, query strings, or dispatch overrides. The subscription is also used
for the offline-Manifest fallback test. Both Manifest profiles must pass a
non-redirecting authenticated preflight. Only sanitized summaries are uploaded.

#### Cloudflare deployment

The Cloudflare deploy, backup, and restore workflows materialize a topology,
resolve exact resource identities through `easyproxyctl`, and keep secret values
in environment variables or standard input. MiSub update retains an encrypted
backup before applying D1 migrations. Configure approval protection on the
`easyproxy-misub-restore` Environment before permitting production restore.

#### ECH token rotation

`.github/workflows/rotate-ech-token.yml` is the only supported rotation entry
point. Protect the `easyproxy-ech-rotation` Environment. Store
`ECH_TOKEN_NEXT`, `EASYPROXY_REPOSITORY_ADMIN_TOKEN`, and
`EASYPROXY_MANAGEMENT_PASSWORD` as secrets in that Environment. Configure
`EASYPROXY_ROTATION_BASE_URL`, `EASYPROXY_ROTATION_PROXY_URL`, and optionally
`EASYPROXY_ROTATION_RUNNER`, `EASYPROXY_MISUB_CONNECTOR_PROFILE_ID`, and
`EASYPROXY_MISUB_MANIFEST_PROFILE_ID` as repository variables. The profile IDs
default to `easyproxies-ech-runtime` and `aggregator-global`. The selected runner
must reach a dedicated EasyProxy validation instance. Repository secrets
`CLOUDFLARE_API_TOKEN`, `ECH_TOKEN`, `MISUB_ADMIN_PASSWORD`, and
`MISUB_MANIFEST_TOKEN` remain available to the gated job. See
[`cloud-operations.md#ech-lifecycle`](cloud-operations.md#ech-lifecycle).

#### Aggregator

The maintained Aggregator workflow currently also consumes these module-
specific values:

| Name | Type | Purpose |
| --- | --- | --- |
| `EASYPROXY_AGGREGATOR_GH_TOKEN` | Secret | Authenticated GitHub crawler access. |
| `EASYPROXY_AGGREGATOR_R2_ACCESS_KEY_ID` | Secret | Current artifact writer key ID. |
| `EASYPROXY_AGGREGATOR_R2_SECRET_ACCESS_KEY` | Secret | Current artifact writer secret. |
| `EASYPROXY_AGGREGATOR_R2_ACCOUNT_ID` | Secret | Current R2 account adapter. |
| `EASYPROXY_AGGREGATOR_ISSUE91_SUB_URL_B64` | Secret, optional | Encoded shared seed relay URL. |
| `EASYPROXY_AGGREGATOR_ISSUE91_UPSTREAM_URL_B64` | Secret, optional | Encoded fallback upstream URL. |
| `EASYPROXY_AGGREGATOR_SHARED_TOKEN` | Secret, optional | Shared source token substituted into the Aggregator runtime config. |
| `EASYPROXY_AGGREGATOR_PUBLIC_BASE_URL` | Variable | Post-deploy artifact base URL. |
| `EASYPROXY_AGGREGATOR_EFFECTIVE_URL` | Variable | Exact canonical stable URL: `<public-base>/subs/effective.txt`. |
| `EASYPROXY_AGGREGATOR_ISSUE91_RELAY_URL` | Variable, optional | Public URL of the separately deployed Issue 91 seed relay. |
| `EASYPROXY_AGGREGATOR_ENABLE_SCHEDULE` | Variable | Enables scheduled runs when `true`. |
| `EASYPROXY_AGGREGATOR_SKIP_ALIVE_CHECK` | Variable, optional | Passes the upstream `SKIP_ALIVE_CHECK` tuning value. |
| `EASYPROXY_AGGREGATOR_SKIP_REMARK` | Variable, optional | Passes the upstream `SKIP_REMARK` tuning value. |
| `EASYPROXY_AGGREGATOR_REACHABLE` | Variable, optional | Passes the upstream `REACHABLE` tuning value. |
| `EASYPROXY_AGGREGATOR_ENABLE_SPECIAL_PROTOCOLS` | Variable, optional | Enables upstream special-protocol processing. |
| `EASYPROXY_AGGREGATOR_LOG_LEVEL_DEBUG` | Variable, optional | Enables upstream debug logging. |
| `EASYPROXY_AGGREGATOR_MIN_STABLE_NODES` | Variable, optional | Absolute promotion floor; defaults to `1`. |
| `EASYPROXY_AGGREGATOR_MIN_SOURCE_COUNT` | Variable, optional | Absolute discovery-source floor; defaults to `1`. |
| `EASYPROXY_AGGREGATOR_MAX_NODE_DROP_RATIO` | Variable, optional | Maximum relative node drop; defaults to `0.60`. |
| `EASYPROXY_AGGREGATOR_MAX_SOURCE_DROP_RATIO` | Variable, optional | Maximum relative source drop; defaults to `0.80`. |

These names are migration adapters, not a second topology authority. Resource
identity and schedule decisions must move behind `easyproxyctl` rather than be
reimplemented in workflow YAML.

#### Seed relay 的现有兼容边界

`deploy-cloudflare.yml` 的 `both` 和 `aggregator-seed-relay` 目标仍部署
`workers/aggregator-seed-relay`。这两个目标要求配置
`EASYPROXY_AGGREGATOR_ISSUE91_UPSTREAM_URL_B64` 和
`EASYPROXY_AGGREGATOR_ISSUE91_RELAY_URL`；前者同步为 Worker secret
`ISSUE91_UPSTREAM_URL_B64`，Base64 编码本身不是加密。

Worker 优先请求上游，仅在显式设置 `ISSUE91_CACHE_URL` 时才在失败后请求缓存。
未配置或配置为空时，上游失败直接返回 502，不再隐式访问维护者的缓存。
需要回退的部署应配置自己控制的缓存地址；现有 workflow 不会同步这个可选 binding，
可通过 `wrangler secret put ISSUE91_CACHE_URL --config workers/aggregator-seed-relay/wrangler.jsonc`
交互式设置（不要把含凭据的 URL 写进仓库或命令行参数）。
公开失败响应只包含固定错误类别及 HTTP 状态等安全诊断，
不回显上游或缓存响应正文、请求 URL 或底层网络异常。

MiSub source synchronization also accepts the optional repository variable
`EASYPROXY_MISUB_ADDITIONAL_SUBSCRIPTIONS_JSON`. Its value is a JSON array of
operator-owned additional subscription URLs. Leave it unset rather than using
the maintainer's endpoints.

The safe object layout, promotion order, and recovery paths are documented in
[`cloud-operations.md#aggregator-publication`](cloud-operations.md#aggregator-publication).

### SpringBok 套件刷新

标准套件使用 `.github/workflows/sba-aggregator-refresh.yml`，不复用上面的旧手动
workflow 名称或 repository secrets。SpringBok 在独立实例 GitHub Environment 中
配置以下七项秘密：`EASYPROXY_R2_ACCESS_KEY_ID`、`EASYPROXY_R2_SECRET_ACCESS_KEY`、
`EASYPROXY_MISUB_ADMIN_PASSWORD`、`EASYPROXY_MANIFEST_TOKEN`、`EASYPROXY_ECH_TOKEN`、
`EASYPROXY_AGGREGATOR_SHARED_TOKEN`、`EASYPROXY_AGGREGATOR_ISSUE91_SUB_URL_B64`。
不要把这些值复制进公开变量、日志或仓库。

Environment 的 `EASYPROXY_SBA_OWNER` 与 `EASYPROXY_SBA_CONFIG` 是公开身份和配置；
repository variable `EASYPROXY_SBA_REFRESH_REGISTRY` 仅索引 production environments。
批准源码 SHA 仍从各实例私有 R2 控制记录读取，不由默认分支或 dispatch 输入覆盖。
两个可选私有种子明确停用时使用 `sba-disabled-source-v1`，不是伪造 token 或 URL。
完整十一项部署秘密与生命周期边界见 [标准套件合同](../.sba/lifecycle.md)。

可选的 [Guest 重新审计](../.sba/aggregator.md#guest-重新审计) 另需各 Environment 单独设置
`EASYPROXY_GUEST_CONFIGS` Secret（已签发的代理凭据，含签名地址或私钥，不由标准部署签发）。
按授权容量配置变量 `EASYPROXY_GUEST_STD_TARGET`、`EASYPROXY_GUEST_WG_TARGET`，手动验证后
才设置仓库变量 `EASYPROXY_GUEST_REFRESH_ENABLED=true`。该开关对登记的所有环境生效。

### Local scripts

Local scripts resolve the environment variable references stored in
`topology.yaml`. GHCR publication additionally accepts `GHCR_USERNAME` and
`GHCR_TOKEN`; prefer environment values over command-line secret arguments.

Never write credentials to Actions summaries, artifacts, deployment manifests,
command lines, committed `.env` files, or public API responses.

<a id="secrets-and-permissions"></a>

## Secrets And Permissions

Topology stores environment variable names only. Resolved values belong in
the repository/Environment scope selected below or the local process environment, and must never enter Git,
artifacts, manifests, summaries, or command arguments that are logged.

Use the [core matrix](#core-matrix) as the single credential-location reference.
The root standalone deploy/backup workflows consume repository secrets; putting
those values only in an Environment does not make them available to these jobs.
SBA instance secrets use their separate prefixed names and instance Environment,
as described under [SpringBok 套件刷新](#springbok-套件刷新).

Use separate DNS and deployment tokens when custom DNS is enabled. The current
`deploy-cloudflare.yml`, `deploy-aggregator.yml`, and `backup-misub.yml` jobs do
not declare a protected Environment. `restore-misub.yml` binds
`easyproxy-misub-restore`, and `rotate-ech-token.yml` binds
`easyproxy-ech-rotation`; configure required reviewers on those Environments.
An `environment:` name alone does not create an approval gate. SBA refresh binds
its selected instance Environment. Pull-request validation has only `contents:
read` permission and no declared secret inputs.

Pass secret values to child processes only through inherited environment
variables or standard input. Do not expose them as PowerShell or executable
arguments because process listings and test captures can persist argv. Scripts
that temporarily map topology references to conventional environment names must
restore the previous process environment in `finally` blocks.

Keep `EASYPROXY_REPOSITORY_ADMIN_TOKEN` out of ordinary deployment jobs. It is
needed because the workflow's default `GITHUB_TOKEN` cannot be treated as a
general repository-secret administrator. Require manual approval on the
`easyproxy-ech-rotation` Environment.
