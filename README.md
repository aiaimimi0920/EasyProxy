# EasyProxy

EasyProxy 把多个上游代理汇集到一个 HTTP / SOCKS5 入口。客户端只需配置一次代理地址；服务端负责检查节点健康、按规则选择出口，并在内嵌的 Web 控制台展示节点、连接和流量。

**它不提供代理节点。** 你可以只运行本地 Go 服务，使用自己的节点或订阅。只有想集中分发来源、自动发布订阅或管理云资源时，才需要 MiSub、Aggregator 或 Cloudflare。

[本机试跑](#quick-start) · [接入上游](#upstream) · [部署选择](#deploy) · [参与开发](#development) · [故障排查](#troubleshooting)

```text
浏览器、系统代理、命令行
          │ HTTP / CONNECT / SOCKS5
          ▼
    EasyProxy 入口 ── 匹配直连规则 ───────────► 目标服务
          │
          └── 需要代理 ──► 健康节点池 ──► 上游代理 ──► 目标服务
                             ▲
                 本地节点、订阅、可选的远端来源
```

<a id="quick-start"></a>

## 本机试跑：先打开控制台

准备 Git 和 Go 1.25 或更高版本。前端资源已随仓库提交；只运行服务不需要 Node.js、Docker、云账号或 `topology.yaml`。首次构建需要下载 Go 依赖。以下命令可在 Bash 或 PowerShell 7 中执行。

```sh
git clone --recurse-submodules https://github.com/aiaimimi0920/EasyProxy.git
cd EasyProxy/service/base
mkdir demo
cp config.local.example.yaml demo/config.yaml
go run -tags "with_utls with_quic with_grpc with_wireguard with_gvisor" ./cmd/easy_proxies -config demo/config.yaml
```

使用新目录，避免覆盖已有配置或复用旧数据库。保持终端运行，在浏览器打开 [本机控制台](http://127.0.0.1:29888/)。也可以在第二个终端检查：

```sh
curl --noproxy "*" http://127.0.0.1:29888/api/nodes
curl --noproxy "*" http://127.0.0.1:29888/api/routing/status
```

[试跑配置](service/base/config.local.example.yaml) 仅监听回环地址，不配置密码，不下载订阅或 GeoIP 数据库。首次启动会创建 `demo/data/data.db`。**此时 `all_total_nodes: 0`、`dispatcher_ready: false` 是预期结果**：管理服务可用，代理池仍在等待节点，`22323` 尚未接收连接。

<a id="upstream"></a>

## 接入上游：再验证一次真实请求

1. 按 `Ctrl+C` 停止刚才的进程。在 `demo/config.yaml` 末尾新增下面的顶层字段，用你有权使用的代理 URI 替换示例。不要把 EasyProxy 自己的入口填作上游。

   ```yaml
   nodes:
     - name: office
       uri: "socks5://127.0.0.1:1080"
   ```

2. 在 `service/base` 重新运行上面的 `go run` 命令。等初始探测结束，再检查 `available_nodes` 是否大于 0、`dispatcher_ready` 是否为 `true`。默认探测会访问外部连通性检测站点；受限网络可把 `management.probe_target` 设为上游可达、支持 `HEAD` 的测试地址。
3. 将客户端 HTTP 或 SOCKS5 代理设为 `127.0.0.1:22323`，或用以下任一命令测试。`--noproxy ""` 用于避免 `NO_PROXY` 让请求绕开本机入口。

```sh
curl --noproxy "" --proxy http://127.0.0.1:22323 --max-time 30 https://example.com/
curl --noproxy "" --proxy socks5h://127.0.0.1:22323 --max-time 30 https://example.com/
```

试跑配置关闭内置分流规则，未命中规则时使用 `PROXY`。想改用订阅，在 YAML 顶层配置 `subscriptions` 列表；想从文件加载，保持 `subscriptions` 为空并设置 `nodes_file`。自动刷新需另行配置。更多字段见 [服务配置说明](service/base/README.md) 和 [带注释的字段示例](service/base/config.example.yaml)。

> **不要把试跑配置直接开放给局域网或公网。** 客户端代理与管理 API 是两个入口。非回环管理监听需要密码；普通池的代理认证要单独配置。不要提交真实配置、订阅 URL、数据库或含认证头的诊断输出。

<a id="deploy"></a>

## 选择运行方式

| 我需要… | 从这里开始 |
| --- | --- |
| 在 Linux / Windows 上安装服务，不装开发环境 | [原生包、校验、升级和回滚](docs/deployment.md#native-install-update) |
| 用 Docker 运行，保留 WebUI 写入的配置 | [镜像、卷和端口](deploy/service/base/README.md) |
| 让多台设备共用一个入口，各自应用不同规则 | [Local Server 与设备 Profile](docs/local-server.md#local-server) |
| 按目标直连、按国家或延迟选节点、保持会话 | [路由策略](docs/routing.md#smart-routing) · [分层选择](docs/local-server.md#device-selection-tiers) |
| 把 Linux / NAS 用作网关 | [透明网关与回滚](docs/routing.md#transparent-gateway) · [NAS 部署](deploy/nas/README.md) |
| 管理远程来源和发布流程 | [来源合并](docs/architecture.md#unified-source-architecture) · [Fork 部署](docs/deployment.md#fork-operator-guide) · [云端运维](docs/cloud-operations.md) |

<a id="development"></a>

## 参与开发

从仓库根目录选择要改的组件。两个 Go 模块独立构建，根目录没有统一的 `go.mod`。

| 入口 | 适合从这里追踪的问题 |
| --- | --- |
| [启动与生命周期](service/base/internal/app/app.go) | 配置加载、SQLite、监控、订阅和网关按什么顺序启动？ |
| [入口分流](service/base/internal/dispatch/) → [节点选择](service/base/internal/outbound/pool/) | 请求为什么走直连，或为什么选中了这个节点？ |
| [管理路由](service/base/internal/monitor/server.go) ↔ [React 控制台](service/base/frontend/src/) | API 路径、认证、页面数据从哪里来？ |
| [来源同步](service/base/internal/subscription/) | 订阅、Manifest 和连接器怎样组成运行时节点？ |
| [easyproxyctl](tools/easyproxyctl/) | 部署拓扑、资源命名和发布清单如何校验？ |

```sh
go -C service/base test -count=1 ./internal/config ./internal/builder
go -C tools/easyproxyctl run ./cmd/easyproxyctl topology validate --file ../../topology.example.yaml
```

改了前端，先在 `service/base/frontend` 执行 `npm ci` 和 `npm run build`，再编译 Go。完整测试矩阵、子模块更新和提交要求见 [开发指南](docs/development.md) 与 [贡献说明](CONTRIBUTING.md)。

<a id="troubleshooting"></a>

## 故障排查

| 现象 | 先检查什么 |
| --- | --- |
| YAML 里没有节点，控制台却显示旧节点 | 检查是否复用了配置目录下的 `data/data.db`。先用全新目录试跑，不要为了对齐示例删除已有数据库。 |
| 能打开控制台，代理端口却拒绝连接 | 先查节点数和 `dispatcher_ready`，再查启动日志里的实际监听地址。普通池、分流入口与 Local Server 的空池行为不同。 |
| 添加了节点，`available_nodes` 仍为 0 | 确认上游协议、账号和探测目标。目标站点不可达与代理认证失败是两类问题，见 [选路诊断](docs/routing.md#selection-diagnostics)。 |
| 编辑配置后没有变化 | 核对进程的 `-config` 或容器实际挂载。`topology.yaml` 不负责在线路由，重新加载配置也不等于刷新订阅。 |
| Docker 已发布 `29888`，宿主机仍打不开 | 容器内的 `127.0.0.1` 不是宿主机。先配置强密码，再调整容器监听和宿主机绑定，见 [容器说明](deploy/service/base/README.md)。 |

[安全边界](docs/security.md) · [运维速查](EASYPROXY_AI_OPERATIONS.md) · [发布检查表](docs/release.md) · [服务许可证及上游致谢](service/base/README.md#credits)
