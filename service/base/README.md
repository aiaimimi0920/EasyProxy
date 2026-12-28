# EasyProxy 本地服务

`easy_proxies` 是 Go 程序入口，发布包中的服务程序名为 `easy-proxy`（Windows 为 `easy-proxy.exe`）。它把 sing-box 数据面、管理 API 和内嵌控制台放在同一进程内。**初次运行请按 [根 README](../../README.md#quick-start) 试跑**；本页用于查配置、构建和排错。

## 选择配置文件

| 文件 | 用途 |
| --- | --- |
| [config.local.example.yaml](config.local.example.yaml) | 本机开发，回环监听、分流开启、空节点。不需要云端服务。 |
| [config.example.yaml](config.example.yaml) | 字段参考，含占位账号和订阅；不是安全的生产配置，也不是所有字段的默认值。 |
| [部署模板](../../deploy/service/base/config.template.yaml) | Docker 初始化用，显式采用 `hybrid` 和容器内的数据路径。 |

程序读取 `-config` 指定的 YAML，省略时读取**工作目录**下的 `config.yaml`。配置文件所在目录决定相对的 `database_path`、`nodes_file`、`geoip.database_path` 和 `routing.rule_files`。服务账号须能写入数据库目录；使用 WebUI 保存设置时还要能更新配置文件。切换配置时先确认没有误用旧数据库。

## 入口与默认值

下表说的是直接解码 YAML 后的默认行为，不代表上面三份示例的显式设置。可对照 [默认值](internal/config/defaults.go)、[分流入口判定](internal/config/dispatch.go) 和 [入站构建](internal/builder/builder.go)。

| 模式或开关 | 实际行为 |
| --- | --- |
| `mode: pool`（默认） | 一个共享入口，`listener` 默认 `0.0.0.0:22323`、`http`。仅本机使用时显式改成 `127.0.0.1`。 |
| `mode: multi-port` | 每个节点独立端口，默认从 `0.0.0.0:25000` 分配。没有普通共享入口。 |
| `mode: hybrid` | 同时提供共享入口和独立端口。宿主机发布范围必须覆盖实际分配的端口。 |
| `routing.enabled: true` | 分流器处理 HTTP、CONNECT 和 SOCKS5。与主入口地址相同则接管；另设地址则可与普通入口并存。 |
| `local_server.enabled: true` | 要求 `pool`、`mixed`、无 `extra_listeners`。独占主入口，使用共享凭据和设备策略，详见 [设备配置](../../docs/local-server.md)。 |
| `management` | 默认开启，控制台和 API 在 `http://127.0.0.1:29888`。默认无密码，只允许回环监听；不要把未认证的管理服务转发到外部。 |

### 节点从哪里来

- `nodes` 是内联节点。`subscriptions` 是订阅 URL 列表，不是代理 URI 列表。只有订阅列表为空时才会读取 `nodes_file`。管理页添加的手动节点保存在 SQLite，默认路径是 `data/data.db`。
- [出站构建器](internal/builder/node_outbound.go) 识别 `http`、`socks5`、`vless`、`vmess`、`ss` / `shadowsocks`、`trojan`、`hy2` / `hysteria2`、`anytls`、`wireguard` / `wg`。订阅中能解析出一行文本，不代表它一定能构建为可用出站。
- 重新加载会重读本地文件，不重新下载远程订阅。刷新来源使用独立的 [订阅管理器](internal/subscription/manager_refresh.go)。远端节点和连接器的生命周期见 [架构说明](../../docs/architecture.md#unified-source-architecture)。
- `GET /api/source-sync/status` 的 `last_manifest_fetch` 记录最近一次清单拉取的尝试数、总耗时（毫秒，含退避）、请求阶段和响应体阶段超时次数；调试摘要也提供这组计数。超时最多重试两次，所有尝试共用 `source_sync.request_timeout`。预算至少 30 秒时，前两次尝试若单次读取响应体阻塞 15 秒会提前让出剩余预算；持续有数据到达的下载仍受原截止时间约束。认证失败或无效 JSON 不重试。

### 为什么节点没有被选中

1. `GET /api/nodes/config` 看配置节点；`GET /api/nodes` 看运行快照。前者不能证明节点已通过探测。
2. 未指定探测目标时使用 [内置目标列表](internal/config/config.go)，周期默认 `2h`。认证冷却或黑名单节流跳过的探测单列为 `skipped`，不计入 `failed`。初次启动健康检查未达标会警告；重载候选未过门槛可触发回滚。
3. 普通池默认 `auto`，`pool.max_retries: 0` 使用默认的两次额外重试，负数才禁用重试。分层选择使用单独的时间和尝试预算。地区、协议、目标冷却和显式固定都可能缩小候选集合，见 [路由说明](../../docs/routing.md)。

## 构建与发布包

在本目录执行。前端未改时可直接使用仓库内已构建的资源；改动后按顺序重新生成再编译，Go 不会自动运行 Vite。

```sh
cd frontend
npm ci
npm run test
npm run lint
npm run build
cd ..
go test -count=1 -timeout=300s ./...
go vet ./...
go build -tags "with_utls with_quic with_grpc with_wireguard with_gvisor" -o easy-proxy ./cmd/easy_proxies
```

Windows 构建将 `-o` 改为 `-o easy-proxy.exe`。Go 依赖使用本目录 `third_party` 的本地替换，不能只复制 `cmd` 与 `internal`。镜像构建还需要根目录与 `upstreams/ech-workers`，请用 [正式 Dockerfile](../../deploy/service/base/Dockerfile)。

原生服务包：`easyproxy-linux-amd64.tar.gz`、`easyproxy-linux-arm64.tar.gz`、`easyproxy-windows-amd64.zip`。安装前核对 [发布清单](../../release-contract.json) 和同版本校验文件。服务安装、升级及回滚只维护在 [原生安装指南](../../docs/deployment.md#native-install-update)。

<details>
<summary>历史界面截图（用于识别页面，字段以当前版本为准）</summary>

![控制台预览 1](./docs/screenshots/1.png)
![控制台预览 2](./docs/screenshots/2.png)
![控制台预览 3](./docs/screenshots/3.png)
![控制台预览 4](./docs/screenshots/4.png)
![控制台预览 5](./docs/screenshots/5.png)

</details>

<a id="credits"></a>

## 许可与致谢

本服务基于 [jasonwong1991/easy_proxies](https://github.com/jasonwong1991/easy_proxies) 二次开发，代理引擎来自 [sing-box](https://github.com/SagerNet/sing-box)。服务目录附有 [GPL v3 许可证](LICENSE)；第三方依赖和子模块请分别查看对应许可证。使用 GeoIP 数据时还须遵守 [数据来源与署名要求](../../docs/routing.md#geoip-data-sources)。
