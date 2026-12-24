"""各次受限恢复的固定父任务与现场绑定。可用入口以当前 manifest 为准。"""
REPAIR_ID = "pristine-initial-deployment"
PARENT_RELEASE = {"sourceSha": "1fc843033ba5f39384772d1dccb4ccd90deda03d", "applicationVersion": "1.0.0"}
PARENT_ERROR = "EASYPROXY_SBA_FAILED_OR_UNKNOWN"
CONTEXT_FIELDS = {"repairId", "parentTaskId", "parentRunId", "requestDigest", "resultDigest", "errorCode"}

# 仅恢复本次在取得 writer 前失败的 update；现场仍为 1.0.20，不把失败目标当作已部署版本。
WRITER_IDLE_REPAIR_ID = "continue-writer-idle-update"
WRITER_IDLE_PARENT_RELEASE = {"sourceSha": "e16166acd5515580b039761df4174dda93b8e631", "applicationVersion": "1.0.21"}
WRITER_IDLE_ACTIVE_RELEASE = {"sourceSha": "103fdb250ad48536ee06d14a887021e803c72511", "applicationVersion": "1.0.20"}
WRITER_IDLE_CONTEXT = {
    "repairId": WRITER_IDLE_REPAIR_ID,
    "parentTaskId": "dc-11293c42b5134efabfefb45113f1691b",
    "parentRunId": 43074691677,
    "requestDigest": "ccfb3bef05197c05dad019b924c2b7a4736b0592d7aa1fe55163973134c0aa56",
    "resultDigest": "02c9a83dc885fb23ea7ca8534435a7928c33423128f0c796793fca20b96c789f",
    "errorCode": "EASYPROXY_SBA_WRITER_UNKNOWN",
}

# 1.1.0 在写入前的 runtime 构建失败；升级必须从实际仍在服务的 1.0.37 开始。
RUNTIME_IDLE_CONTEXT = {
    "repairId": "continue-runtime-idle-update",
    "parentTaskId": "dc-eeb754e1fb1642e38efa59ce5a5cd302",
    "parentRunId": 51481831507,
    "requestDigest": "b74deb6bdeeaa1b739a1f04498b1e3ab46adfe92bf599286407762638a75afb4",
    "resultDigest": "095f726dc1c09c871a70d1d09d9483be30623924788375cbb2e93024c2f09764",
    "errorCode": "EASYPROXY_SBA_RUNTIME_UNKNOWN",
}
RUNTIME_IDLE_PARENT_RELEASE = {"sourceSha": "dc301503b1c38e65d09d11bae07d33f5b78be64e", "applicationVersion": "1.1.0"}
RUNTIME_IDLE_ACTIVE_RELEASE = {"sourceSha": "957279ae0c34bd722c29fa3c93ec95c697a6e20d", "applicationVersion": "1.0.37"}

SYNC_REPAIR_ID = "replace-partial-managed-sync"
SYNC_PARENT_RELEASE = {"sourceSha": "ecf10c1c8f14bc561c186b98b092860f9c4755ab", "applicationVersion": "1.1.1"}
SYNC_CONTEXT = {
    "repairId": SYNC_REPAIR_ID,
    "parentTaskId": "dc-bbc1ee6ec4cd4818aef821abc21f80f4",
    "parentRunId": 51485151996,
    "requestDigest": "dec826c5c3ca79a759d12f97ec0208bd30f86460d879de8a72388df05203c2db",
    "resultDigest": "167fe85bc0a1234a94e8780c29c54a6f81d97fa03d1b18facfce3e8a7d3648e2",
    "errorCode": "EASYPROXY_SBA_SYNC_UNKNOWN",
}

# 此操作只恢复已核实的这一份失败回执，不是通用的部分发布接管入口。
GITHUB_REPAIR_ID = "continue-github-initial-deployment"
GITHUB_PARENT_RELEASE = {"sourceSha": "9f1c66030fb2913f43401da8cf6328ef57608bf3", "applicationVersion": "1.0.1"}
GITHUB_CONTEXT = {
    "repairId": GITHUB_REPAIR_ID,
    "parentTaskId": "dc-d5f5ecfba7e94f49b9f088dfed7ff496",
    "parentRunId": 40272310671,
    "requestDigest": "60a7f6dcdb72f083a279e156b85357bdf14a474f5d4e3b070a80ca90d0f56372",
    "resultDigest": "b8aa25d210dbc5f2feb3df0c4d3a1f1dfad9f80b998603b7033e233becbfc03a",
    "errorCode": "EASYPROXY_SBA_GITHUB_UNKNOWN",
}

PAGES_REPAIR_ID = "continue-pages-initial-deployment"
PAGES_PARENT_RELEASE = {"sourceSha": "cdc04e167e951850c00cb8b1fe0c44878c4a118e", "applicationVersion": "1.0.2"}
PAGES_CONTEXT = {
    "repairId": PAGES_REPAIR_ID,
    "parentTaskId": "dc-c982bc121b8548d78474848a8065b296",
    "parentRunId": 40280908267,
    "requestDigest": "8165c2e348839267a8693e8a06f1d110e53be2047406be9d6aec3ec32f74345a",
    "resultDigest": "0e6d8cc8b2e6dd1a15f64ddcfffc308a2a9d5b753cd8f8ea273a7b33495265a1",
    "errorCode": "EASYPROXY_SBA_PAGES_UNKNOWN",
}

ASSETS_REPAIR_ID = "continue-pages-assets-deployment"
ASSETS_PARENT_RELEASE = {"sourceSha": "097ef164bd8980e880cb8044f24f5bad4be1ef69", "applicationVersion": "1.0.3"}
ASSETS_CONTEXT = {
    "repairId": ASSETS_REPAIR_ID,
    "parentTaskId": "dc-3dad4093eba94806b436848210a958fb",
    "parentRunId": 40288989518,
    "requestDigest": "7b1360af73689f933536b3e9297ce073cf1cd202a1e90d2842d2c461a566a38d",
    "resultDigest": "7ccfdffe0f7a0b5e3d19283c992e1788a1fd4e43810efac3411c70b5fe734170",
    "errorCode": "EASYPROXY_SBA_PAGES_UNKNOWN",
}

# generation 在任何移交之前失败；资源仍属于 1.0.3，不将 previous 版本误作现场版本。
GENERATION_REPAIR_ID = "continue-generation-initial-deployment"
GENERATION_PARENT_RELEASE = {"sourceSha": "c1dee04af9b0157551f316586d1a9a881e3f13ac", "applicationVersion": "1.0.4"}
GENERATION_CONTEXT = {
    "repairId": GENERATION_REPAIR_ID,
    "parentTaskId": "dc-a541706c25ec4b25a446013a86acab17",
    "parentRunId": 40311072936,
    "requestDigest": "3e89453fa2a6eef210b90f2fb759e59806b792851baff45f1b865294ad29cc0e",
    "resultDigest": "b66b1d96c2eb4c492abc15c4600b40de40a8f6f2921cfdd180504342f170a16c",
    "errorCode": "EASYPROXY_SBA_GENERATION_UNKNOWN",
}

# 仅本次已明确批准的 1.0.5 Pages UNKNOWN；不复用任何祖先任务的批准。
PAGES_DIAGNOSTIC_REPAIR_ID = "continue-pages-diagnostic-deployment"
PAGES_DIAGNOSTIC_PARENT_RELEASE = {"sourceSha": "1e4334dcd2bb6f4dbb344740b430329bce61a341", "applicationVersion": "1.0.5"}
PAGES_DIAGNOSTIC_CONTEXT = {
    "repairId": PAGES_DIAGNOSTIC_REPAIR_ID,
    "parentTaskId": "dc-7affcab05da84f4f938d4430aa9b4799",
    "parentRunId": 40323259410,
    "requestDigest": "184a62ffe67bb6e1c9b7823a1c9a6a9dcdae2f37fe483ca70a41b0d191eb554f",
    "resultDigest": "618a2ecedcc93195d2459775ae4ea1eb87489bb460e5157bb36159620f48dd03",
    "errorCode": "EASYPROXY_SBA_PAGES_UNKNOWN",
}

# 最新生成失败尚未移交；previous=1.0.7，真实资源父版本仍为1.0.5。
GENERATION_OUTPUTS_REPAIR_ID = "continue-generation-outputs-deployment"
GENERATION_OUTPUTS_PARENT_RELEASE = {"sourceSha": "89cb8f23394c988570141d0cc15105c86aa98248", "applicationVersion": "1.0.7"}
GENERATION_OUTPUTS_CONTEXT = {
    "repairId": GENERATION_OUTPUTS_REPAIR_ID,
    "parentTaskId": "dc-d8fbaaa6c7404904928900e9f6a8c9f1",
    "parentRunId": 40358960520,
    "requestDigest": "34d4657c1a29867fd8f0921e2498cc496e04927183dd08388afdc9fdaf80fb5f",
    "resultDigest": "99c35c8e9074de444ff6eb71dec0cd7e1b5c9ec40622317e3f51a17c18f8a4d8",
    "errorCode": "EASYPROXY_SBA_GENERATION_OUTPUTS_UNKNOWN",
}

# 本次资产验证失败已经移交且写入1.0.9元数据；previous和资源父版本相同。
PAGES_ASSET_PROTOCOL_REPAIR_ID = "continue-pages-asset-protocol-deployment"
PAGES_ASSET_PROTOCOL_PARENT_RELEASE = {"sourceSha": "50d33cfed123439c77b05e89e059863185cd75b1", "applicationVersion": "1.0.9"}
PAGES_ASSET_PROTOCOL_CONTEXT = {
    "repairId": PAGES_ASSET_PROTOCOL_REPAIR_ID,
    "parentTaskId": "dc-61ea1053fb0d425a9c755531a9e998af",
    "parentRunId": 40396870242,
    "requestDigest": "6dd8f106b22a620d3e87e5488f8644f1cf1ff2dba6bee2292b14b9f6ea05886e",
    "resultDigest": "f20967ee8d4eaa1ea9621ce18ffecbb1dcb9862c4981d8f31596864666397474",
    "errorCode": "EASYPROXY_SBA_PAGES_ASSET_VERIFY_UNKNOWN",
}

# 全新实例在生成阶段失败，尚无 writer；不复用旧实例的移交入口。
FRESH_PRISTINE_REPAIR_ID = "continue-fresh-pristine-deployment"
FRESH_PRISTINE_PARENT_RELEASE = {"sourceSha": "105e7128da842f738501c48866a5b6dfe597a827", "applicationVersion": "1.0.11"}
FRESH_PRISTINE_CONTEXT = {
    "repairId": FRESH_PRISTINE_REPAIR_ID,
    "parentTaskId": "dc-92bbbbc744784ec6adf13a37ddd68f97",
    "parentRunId": 40468362650,
    "requestDigest": "7719f5c388120908e7bcab7041f64238b70a3d560cdf253629432e0eede60f75",
    "resultDigest": "e9cdf761766d40155f42cbd070622fb08e02e18dfe8880c76976d6e34939ef6f",
    "errorCode": "EASYPROXY_SBA_GENERATION_OUTPUTS_UNKNOWN",
}

# 本次首次域名 PUT 已成功，只有响应解析失败；不得再 attach 或重放已完成阶段。
FRESH_DOMAIN_REPAIR_ID = "continue-fresh-domain-ack-deployment"
FRESH_DOMAIN_PARENT_RELEASE = {"sourceSha": "b502f88e04958611467c187c0fa42784a944c08a", "applicationVersion": "1.0.12"}
FRESH_DOMAIN_CONTEXT = {
    "repairId": FRESH_DOMAIN_REPAIR_ID,
    "parentTaskId": "dc-730884501d3a4bea85ebea4795196e81",
    "parentRunId": 40480678166,
    "requestDigest": "89084772a738ae2c9bab1e91e40b73bc6e0a87d019161d50ab9ccfc6aa9e3f32",
    "resultDigest": "e5f92456a43f07d8b6735919996921168eb67458f183bf5193cd3b30ec18d914",
    "errorCode": "EASYPROXY_SBA_EDGE_UNKNOWN",
}

# 仅本次普通升级在持久备份前失败；不能用于已尝试迁移或发布的 UNKNOWN。
MIGRATION_REPAIR_ID = "continue-update-before-backup"
MIGRATION_PARENT_RELEASE = {"sourceSha": "bd79f3330e846673b5c77e1fe582060895bb90cf", "applicationVersion": "1.0.14"}
MIGRATION_ACTIVE_RELEASE = {"sourceSha": "24b26417b57bd3fc4ffd3f3fb0334c3155373460", "applicationVersion": "1.0.13"}
MIGRATION_CONTEXT = {
    "repairId": MIGRATION_REPAIR_ID,
    "parentTaskId": "dc-441fc65dc20e4b63b58ba65920159a7f",
    "parentRunId": 42360503031,
    "requestDigest": "80f490aa182b9da0c406e47e8bd403d25b544d5428635a95b064379548d876fb",
    "resultDigest": "58e0240c6234d88a581023e294e178cd78bd87ec9e088796045af3302929019e",
    "errorCode": "EASYPROXY_SBA_MIGRATION_UNKNOWN",
}

# 仅准确 1.0.15 在晋级 claim 前停止；旧备份/阶段/active/stable 全部保留。
PROMOTION_REPAIR_ID = "continue-update-before-promotion"
PROMOTION_PARENT_RELEASE = {"sourceSha": "87f60967723e1fb11188ca375057dfaac52e93ab", "applicationVersion": "1.0.15"}
PROMOTION_CONTEXT = {
    "repairId": PROMOTION_REPAIR_ID,
    "parentTaskId": "dc-d17eef8a70434871883f85d92219af62",
    "parentRunId": 42365774495,
    "requestDigest": "5c9d7158153a46578f66eb02d5db9c1714057117e4e20554c06778eb9b86fe71",
    "resultDigest": "41a40df671b5324745a0bca628ca730a3fd22c757fc5624fb9b43de563ee545b",
    "errorCode": "EASYPROXY_SBA_PROMOTION_UNKNOWN",
}

# 准确 1.0.16 在 Worker 覆盖前被旧 active 校验拒绝；公开仍为 1.0.15。
EDGE_REPAIR_ID = 'continue-update-partial-publication'
EDGE_PARENT_RELEASE = {'sourceSha': '6b35a53ecd4f085af2526118cbd84a8e644675c3', 'applicationVersion': '1.0.16'}
EDGE_CONTEXT = {
    'repairId': EDGE_REPAIR_ID,
    'parentTaskId': 'dc-a140d70d79d1403d96ace01d07c4a677',
    'parentRunId': 42376441530,
    'requestDigest': 'bc99768c48c2bc9d3af30599b20fe2c8dcb0dffaba93aaa5378a463e3bf986a1',
    'resultDigest': 'cc04cd0c79f5597ef655b8bc5bcf87d785c215c3236f9b1bb463138f7aecb74b',
    'errorCode': 'EASYPROXY_SBA_EDGE_UNKNOWN',
}

# 准确 1.0.17 只复制首个 immutable release 后停止，旧 stable 尚未修改。
PROMOTION_COPY_REPAIR_ID = 'continue-update-after-first-release-copy'
PROMOTION_COPY_PARENT_RELEASE = {'sourceSha': '7b36a847bc5d527a34e79f498feb783026594a09', 'applicationVersion': '1.0.17'}
PROMOTION_COPY_CONTEXT = {
    'repairId': PROMOTION_COPY_REPAIR_ID,
    'parentTaskId': 'dc-47580752d6844c73a8c3da3b6ea47569',
    'parentRunId': 42379246256,
    'requestDigest': '5d893c823f607bdd40b5a4f6264d48e74034a62338b68783538b06cf5eb53930',
    'resultDigest': '9a7e932bc6754a457cc8753edb1a1acbf7281b03f06e15df5a35e03c9cc12e91',
    'errorCode': 'EASYPROXY_SBA_PROMOTION_UNKNOWN',
}


# 准确 1.0.26 在消费审计超时后停止；active/stable 仍为 1.0.24，Worker/Pages 已发 1.0.26。
AUDIT_TIMEOUT_REPAIR_ID = "continue-update-after-audit-timeout"
AUDIT_TIMEOUT_PARENT_RELEASE = {"sourceSha": "588820af544fd0df307dbc528451854dc8ffe5f6", "applicationVersion": "1.0.26"}
AUDIT_TIMEOUT_ACTIVE_RELEASE = {"sourceSha": "db09ee2e752cd566097b9eb91b370f4a71ea26e4", "applicationVersion": "1.0.24"}
AUDIT_TIMEOUT_CONTEXT = {
    "repairId": AUDIT_TIMEOUT_REPAIR_ID,
    "parentTaskId": "dc-a0aceaf4d18745bda28ce98e912663e2",
    "parentRunId": 44987638372,
    "requestDigest": "f27c2cf610a1cff51468432a89a43409eee5dafe3a881cf4b1ab9589a71e72d1",
    "resultDigest": "2a2c4b5ee5eff7557589892b6b1ba3d566abd5008f97b9f56157182534975f75",
    "errorCode": "EASYPROXY_SBA_AUDIT_UNKNOWN",
}

# 仅恢复本次在取得 writer 前停止的未占锁升级链；现场仍为 1.0.28。
GENERATION_CONFIG_IDLE_REPAIR_ID = "continue-generation-config-idle-update"
GENERATION_CONFIG_IDLE_PARENT_RELEASE = {"sourceSha": "e49cb3fd5cfc4dc8f573e3493563b18b31dbff12", "applicationVersion": "1.0.30"}
GENERATION_CONFIG_IDLE_ACTIVE_RELEASE = {"sourceSha": "07e839c35c3e4eb0c01e03fac07654ecb0f5c724", "applicationVersion": "1.0.28"}
GENERATION_CONFIG_IDLE_CONTEXT = {
    "repairId": GENERATION_CONFIG_IDLE_REPAIR_ID,
    "parentTaskId": "dc-66400fd2f33c46db86d1cd37c3ea21ee",
    "parentRunId": 47076921895,
    "requestDigest": "a3a81ac4a3e84c15642d9f8adc1938a7e0fd071ad106c1e387248a591c63cb31",
    "resultDigest": "3603bf9e689176db70606397f01e5b3704678ea52bfc17713d555db99c50fefb",
    "errorCode": "EASYPROXY_SBA_WRITER_UNKNOWN",
}
