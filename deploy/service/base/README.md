# 用 Docker 运行 EasyProxy

本页面向持有完整仓库、想直接使用 [Compose 文件](docker-compose.yaml) 的开发者。以下命令从仓库根目录执行，使用 PowerShell 7。安装已发布版本可改用 [宿主机部署脚本](../../../docs/deployment.md#root-host-deploy-standard)，不要让两套流程共同控制一个容器或一份配置。

## 1. 准备运行配置

```powershell
git submodule update --init --recursive
pwsh ./scripts/initialize-config.ps1 -Target runtime
```

编辑 `deploy/service/base/config.yaml`。确保它是**可写的文件**，不是同名目录；`deploy/service/base/data` 也要能持久写入。初始化用的 [模板](config.template.yaml) 不是一份已经能转发流量的配置：

| 模板中的值 | 启动前要做什么 |
| --- | --- |
| `mode: hybrid`，HTTP 共享入口 `0.0.0.0:22323`，独立端口从 `25000` 开始 | 给 `listener` 和 `multi_port` 分别设置代理认证。只需共享端口可改成 `pool`，同时从私有 Compose 配置移除多端口发布 |
| `management.listen: 127.0.0.1:29888`，密码为空 | 仅容器内回环可访问。宿主机要访问时，先设强管理密码，再改成 `0.0.0.0:29888`，并按下一节限制宿主机绑定 |
| `subscriptions: []`，`subscription_refresh.enabled: true`，`source_sync.enabled: false` | 填入自己的 `nodes` 或 `subscriptions`。启用刷新不会生成节点；如需远端清单，替换全部示例地址并配置令牌 |
| `geoip.enabled: true`，开启自动更新 | 准备对应数据库和更新网络，或不用时显式关闭。不要把它当作地区监听端口 |
| `local_server.enabled: false`，`gateway.enabled: false` | 模板中的 `mode: tun` 不会自行启动网关。设备策略和 TUN 有不同前置条件，见下文 |

容器里的 `127.0.0.1` 指向容器本身，不是宿主机上的代理。如果只想验证代码，用 [本机试跑](../../../README.md#quick-start) 更简单。

## 2. 限制访问范围并启动

原始 Compose 默认使用外部网络 `EasyAiMi`、容器名 `easy-proxy` 和镜像 `easy-proxy/easy-proxy:local`，三个端口映射均未限制宿主机地址。下面为**全新实例**指定独立名称、网络和仅本机可访问的端口。确认端口与数据目录没有被其他实例占用。环境变量在当前会话生效，后续管理时需沿用相同值。

```powershell
$compose = 'deploy/service/base/docker-compose.yaml'
$env:EASY_PROXY_SERVICE_CONTAINER_NAME = 'easyproxy-demo'
$env:EASY_PROXY_SERVICE_NETWORK_ALIAS = 'easyproxy-demo'
$env:EASY_PROXY_SERVICE_NETWORK = 'easyproxy-demo-net'
$env:EASY_PROXY_SERVICE_IMAGE = 'easyproxy-demo:local'
$env:EASY_PROXY_SERVICE_POOL_PORT_BINDING = '127.0.0.1:22323:22323'
$env:EASY_PROXY_SERVICE_MANAGEMENT_PORT_BINDING = '127.0.0.1:29888:29888'
$env:EASY_PROXY_SERVICE_MULTI_PORT_BINDING = '127.0.0.1:25000-25500:25000-25500'
docker compose -p easyproxy-demo -f $compose config --quiet
docker network create easyproxy-demo-net
docker compose -p easyproxy-demo -f $compose up -d --build easy-proxy
docker compose -p easyproxy-demo -f $compose ps
```

`docker network create` 只在首次创建时执行。端口映射不会限制同一 Docker 网络中的其他容器；不要把不可信服务放进该网络。端口范围 `25000–25500` 不会自动扩展，也不会因为服务改成 `pool` 就自动从 Compose 消失。

## 3. 验证，而不只看容器状态

1. 打开 [管理页](http://127.0.0.1:29888/)，验证需要登录。页面不可达时核对容器内监听地址、管理密码要求和宿主机发布地址。
2. 检查可用节点、上游协议与探测目标。`GET /api/nodes?only_available=1` 过滤运行快照，`prefer_available=1` 仅改变排序。`GET /api/best-proxy?top=5` 返回候选排名，**不是可用代理地址保证**：`proxy_url` 由多端口配置和节点端口拼成，可能含 `0.0.0.0`，也不保证对应端口已绑定、发布或通过认证。
3. 配好客户端代理认证，发一次经共享入口的请求，核对响应及流量计数。以下示例适用于配置了 HTTP 代理用户名的普通池；将 `my-user` 换成自己的用户名，由 curl 交互询问密码。

```powershell
curl.exe --noproxy "" --proxy http://127.0.0.1:22323 --proxy-user my-user --max-time 30 https://example.com/
```

[Local Server](../../../docs/local-server.md#local-server) 需要 `pool`、`mixed`、统一凭据且没有额外入口；只发布共享端口和必要的管理端口。透明网关还需要 Linux 网络能力、设备、路由与回滚准备，不能只改模式，见 [网关指南](../../../docs/routing.md#transparent-gateway) 和 [NAS 指南](../../nas/README.md)。

## 配置、数据与升级

- `./config.yaml` 挂载为 `/var/lib/easyproxy/config/config.yaml`，`./data` 挂载为 `/var/lib/easyproxy`。模板的数据库是 `/var/lib/easyproxy/data/data.db`，对应宿主机的 `deploy/service/base/data/data/data.db`。备份时同时保留配置和一致的数据库快照。
- [入口脚本](docker-entrypoint.sh) 在已有运行文件时跳过首次初始化。缺失时优先使用 bootstrap JSON（也可由导入码生成），无 bootstrap 时才复制镜像的 `/etc/easyproxy/config.yaml`。上面的 Compose 流程预先创建并挂载运行文件，不依赖该复制步骤。
- 显式提供 bootstrap 还可能启动周期同步并重启进程。仓库生成脚本默认允许同步，单次导入要先核对 `syncEnabled`，详见 [私有配置分发](../../../docs/deployment.md#service-base-config-distribution)。不要同时运行多个配置写入者。
- 可选的 `cloudflared` DNS 代理由 `EASY_PROXY_DNS_PROXY_ENABLED` 控制，默认为 `0`；它和 Go 配置的 `dns`、网关 DNS 不是同一开关。
- 升级前记录镜像摘要、挂载和网络，验证备份和恢复步骤。GHCR 更新与回滚入口见 [部署流程](../../../docs/deployment.md#quickstart) 和 [发布验收](../../../docs/release.md#release-checklist)。不要以重新初始化替代恢复。

## ECH 与优选 IP

[正式镜像](Dockerfile) 包含 `/usr/local/bin/ech-workers`、`/usr/local/bin/cfst` 和 `/usr/share/easyproxy/cfst/ip.txt`。这是本地连接器的工具，不会替你部署远端 Worker。

- 本机生成：配置 `ech_worker` 模板及 `source_sync.connector_runtime.preferred_ip`，认证后调用 `POST /api/connectors/config/:name/preferred-ips/refresh`，把 `:name` 换成编码后的模板名。生成的变体留在本地，不必修改 MiSub。例：

```json
{"top_count":5,"latency_threads":200,"latency_samples":4,"max_loss_rate":0,"all_ip":false}
```

- 集中维护：另用 [优选脚本](scripts/update_ech_preferred_ips.ps1)，以 `-TopologyPath` 指定拓扑，`-ReuseResultCsvPath` 可复用测速结果。只有确认要改远端 Profile 后才指定 `-ApplyToMiSub`。端口延迟排名不能代替认证、握手和真实转发验证。

更多操作见 [运维速查](../../../EASYPROXY_AI_OPERATIONS.md)；隔离测试入口是 [Local Server 验收脚本](scripts/validate-local-server-device-profiles.ps1)。
