# 本地 WireGuard 依赖

源为 `github.com/sagernet/wireguard-go` 的 `v0.0.1-beta.7`（`0a7ffb1ab95e8305cddb1e43ff454b7e06c57c66`）。保留库源码、测试、模块声明及 MIT 许可证。

唯一行为修改：回补上游 `f74ff38` 的 `Device.Close` 锁顺序修复。关闭与 `EventUp` 同步获取 `state`、`ipcMutex`；否则立即重载或关闭有机会永久阻塞。`v0.0.2-beta.1` 的 `conn.Bind.Send` 与 `conn.Listener` 已与此项目固定的 sing-box 不兼容。

回归入口：`TestWireGuardRuntimeLoopbackStart`，使用 `with_wireguard with_gvisor`，只访问本地回环。将来更新 sing-box 后，在重复启停通过且上游签名兼容时移除此 `replace`。
