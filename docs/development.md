# EasyProxy 开发与验证指南

## 适用范围

面向修改本仓库代码或文档的开发者。第一次启动请看 [本机试跑](../README.md#quick-start)；安装软件不需要执行下面的整套开发检查。

## 目录

- [确定组件与变更边界](#development-standard)
- [按组件验证](#verification)
- [同步上游](#upstream-sync)

<a id="development-standard"></a>
<a id="DEVELOPMENT_STANDARD"></a>

## 确定组件与变更边界

先用 `git submodule update --init --recursive` 取得主仓库锁定的依赖。两个 Go 模块各自声明 Go 1.25.0；前端和 Python 测试可对齐 [CI](../.github/workflows/reusable-validate.yml) 的 Node.js 22、Python 3.10。使用隔离的 Python 环境，不要把部署密钥作为测试输入。

| 修改对象 | 从哪里追踪 | 容易遗漏的验证 |
| --- | --- | --- |
| 启动、配置、节点 | `service/base/internal/{app,config,boxmgr,store}` | 首次加载、重载失败与回滚；重载不能把旧快照写回新配置 |
| 订阅和连接器 | `service/base/internal/subscription` | Manifest 不可达、空结果、超时和取消；旧进程何时退出 |
| 路由和选点 | `service/base/internal/dispatch`、`outbound/pool` | 认证、直连、硬筛选、不同 Profile、TCP 与 UDP 边界 |
| 管理 API 与控制台 | `service/base/internal/monitor`、`service/base/frontend/src` | 服务端校验、并发版本冲突、错误提示、实际嵌入的静态资源 |
| 拓扑和资源身份 | `tools/easyproxyctl` | 确定性命名、部署清单、更新时拒绝错误资源身份 |
| 发行与运维 | `scripts`、`deploy`、`.github/workflows` | [发布合同](../release-contract.json)、权限、回滚和 Fork 默认值 |

### 先找实际生效的配置

`topology.yaml` 决定部署资源，不是在线策略。`deploy-host.ps1` 默认使用启动脚本旁的 `easyproxy-runtime.yaml`；仓库内运行 `scripts/initialize-config.ps1 -Target runtime` 创建的是 `deploy/service/base/config.yaml`。同时使用这两个流程时显式传 `-RuntimeConfigPath`，不要让两个进程分别维护不同副本。直接运行服务则以 `-config` 为准。详见 [配置与数据流](architecture.md#architecture)。

### 修改约束

- 外部输入在服务端验证。配置保存、候选生效和健康通过是三个不同结果。保留写入串行化、版本检查、失败回滚和连接器清理；遇到冲突先重读，不用旧值强行覆盖。
- 兼顾健康探测、并发拨号、超时、取消和退出路径。热路径避免无界分配、重复 DNS、在锁内发请求。注释解释不变量和失败语义，不把维护计划写成既有功能。
- 不能只靠全文检索判定死代码。区分发布标签、平台文件、测试、脚本入口、反射注册、嵌入资源、迁移和对外 API。改生成物要改源文件并重新生成。
- 使用新目录、临时端口和标记清晰的测试容器。未经授权不得连接、替换或停止既有实例，不用真实订阅、令牌、数据库或含密钥的诊断输出做夹具。

### 文件规模

| 有效行 | 评审要求 |
| --- | --- |
| ≤250 | 推荐按单一职责组织，常见为 100–250 行；不为凑行数合并无关逻辑 |
| 251–500 | 检查职责与可测试性 |
| 501–700 | 软上限，说明不可拆原因、风险、保护测试和后续拆分点；不要在大文件继续堆新职责 |
| >700 | 当前 checker 硬上限违规，先按职责拆分，不能新增豁免绕过检查 |

[检查器](../scripts/check-effective-lines.py) 只统计 Git 跟踪且匹配 `INCLUDED_PREFIXES` 和支持扩展名的文件，按各语言规则扣除空行与注释。它不遍历子模块内部，也不覆盖 `.sba/`、根启动脚本或尚未跟踪的新文件。新文件要单独复核。基线用于阻止新增硬超限、历史超限增长和过期例外；不得通过压行、移出扫描目录或修改阈值规避。

<a id="verification"></a>

## 按组件验证

命令从仓库根目录开始，除非另有标注。迭代时先跑针对改动的测试，交付前覆盖受影响组件、依赖方和异常路径。记录修改前后的有效行数、实际运行的命令、未验证的环境和风险。

```sh
python -m pip install -r requirements-ci.txt
python scripts/check-effective-lines.py
python scripts/check-go-format.py service/base/cmd service/base/internal tools/easyproxyctl
python -m pytest -q tests
python -m unittest discover -s upstreams/aggregator/tests -p "test_*.py" -v
python scripts/validate-release-contract.py
git diff --check
git status --short
```

- **本地服务**：按 [服务构建顺序](../service/base/README.md) 执行。改前端时先 `npm ci`、`npm run test`、`npm run lint`、`npm run build`，检查 `internal/monitor/assets` 中 HTML 引用和哈希文件，再编译 Go。只运行 Vite 开发服务器不能验证嵌入资源。
- **CLI**：执行下列命令；`-C` 后的路径和 `--file` 的相对基准不同。

```sh
go -C tools/easyproxyctl test -count=1 ./...
go -C tools/easyproxyctl vet ./...
go -C tools/easyproxyctl run ./cmd/easyproxyctl topology validate --file ../../topology.example.yaml
```

- **MiSub**：在 `upstreams/misub` 执行 `npm ci`、`npm run test:run`、`npm run build`。改 Manifest 或存储时分别验证受影响的 D1、KV、SQLite 及兼容路径。改 `.sba/` 也需运行其对应测试，根 `tests` 不自动包含它们。
- **文档**：使用 UTF-8 无 BOM。`docs/` 主题文件使用小写短横线文件名、唯一的 `# EasyProxy …` 标题、适用范围和目录；保留对外锚点。核实命令、相对链接、示例与真实默认值，执行 `python -m pytest -q tests/test_operator_documentation.py`。纯文档调整不要求发布二进制。
- **镜像与集成**：运行时、嵌入资源、认证或部署拓扑有变化时用正式 Dockerfile 构建，按 [发布检查表](release.md#release-checklist) 做隔离验收。涉及布局、登录、设备、路由或监控语义还需用最终镜像做桌面与移动浏览器检查。透明网关和 TUN 变更运行 `scripts/validate-transparent-gateway.ps1` 和对应 Linux 场景。Windows 临时目录的安装模拟不能证明 Linux 真机安装通过。

逐项核对 `git diff` 与未跟踪文件，特别是私有配置和生成物。单测、镜像启动、真实转发和正式发布分开记录：HTTP 200 不能证明异步刷新完成，容器运行中也不能证明出口可用。发布另核版本、摘要、签名、目标架构、数据与权限、镜像拉取、配置分发产物及回滚材料。

<a id="upstream-sync"></a>

## 同步上游

[子模块配置](../.gitmodules) 固定了 MiSub、Aggregator 和 ECH 的公开 Fork。`workers/ech-workers-cloudflare` 是本仓库维护的 Worker 部署代码，不等于 `upstreams/ech-workers` 的 Go 客户端。

1. 一次处理一个上游。记录主仓库原 gitlink、Fork 提交与官方基线，检查该组件的 `UPSTREAM.md` 和本地补丁；不要直接用 `git submodule update --remote` 跟随分支头。
2. 在 Fork 中移植、解决冲突、跑组件验证并先合入 Fork。主仓库只指向已公开可拉取的提交，必要的适配单独说明。
3. 从干净的递归检出验证构建、消费方合同及回滚。按 [同步 PR 模板](../.github/PULL_REQUEST_TEMPLATE/upstream-sync.md) 提供基线、差异、保留补丁、前后 SHA、验证和回退点。回滚需同时考虑数据迁移，不只切回 gitlink。
