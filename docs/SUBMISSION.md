# FleetGuard 参赛交付说明

FleetGuard 帮车队管理员在同一页面确认车辆的位置、运行状态和上报时效，再按时间回看行程。实时接收接口、GPS 视图和历史回放可在本地运行。Condense 工作区的转换、输出和连续消息验证由下方部署步骤完成。

## 数据流

```mermaid
flowchart LR
  subgraph condense[Condense 工作区 · 待部署验证]
    sim[Data Simulator Test_1] --> raw[Kafka quantdps_monitor]
    raw --> transform[筛选车辆遥测与转换字段]
    transform --> output[团队输出 Topic]
  end
  subgraph fleet[FleetGuard 实时模式]
    ingest[HTTP POST 接收] --> history[(JSONL 历史)]
    history --> queries[最新位置与轨迹查询]
    queries --> dashboard[GPS 视图 · 车辆状态 · 历史回放]
  end
  output -. HTTPS 输出或接入程序 .-> ingest
  test[本地合成遥测] --> ingest
```

实线表示每个环境内部的依赖。虚线表示待完成的工作区连接。历史日志 `logs` 模式和合成 `demo` 模式可按 [README](../README.md) 独立复现。

## 在 Condense 联调

1. 在团队工作区运行 Data Simulator `Test_1`，订阅 `quantdps_monitor` 并观察多个车辆 ID 和持续递增的事件时间。以实际 Kafka 消息值确认 JSON 结构、Topic 权限、保留期限、分区和消费者组设置。控制台生成日志可以用于分析样本，连续订阅用于验证传输。
2. 在 Condense 管道中配置团队的清洗与转换步骤。筛选 `fleet_telemetry` 记录，校验车辆 ID、事件时间和 GPS 数值范围，保留车速、点火、航向与上报精度。将转换后的事件写到团队获准使用的输出 Topic。[Condense 管道配置](https://docs.zeliot.in/condense/condense-app-getting-started/pipelines)
3. 使用 [README 的实时模式](../README.md#实时模式) 启动 FleetGuard。若工作区允许 HTTPS 输出携带 JSON 消息值和 `Authorization: Bearer …` 请求头，将输出指向可达的 HTTPS 接收地址。当前本地服务绑定 `127.0.0.1`，远程输出需要已授权的 HTTPS 入口转发到本地服务。若工作区输出连接器无法配置请求头，使用获准访问工作区的 Kafka 接入主机执行下一节命令。[Condense HTTPS 输出连接器](https://docs.zeliot.in/condense/connectors-in-condense/available-connectors)
4. 用模拟器新事件验证页面出现车辆且事件时间持续变化，暂停上报后等待车辆达到过期阈值，再恢复上报。载入一段轨迹并检查时间顺序。重启 FleetGuard 后用同一个日志目录确认历史仍可查询。记录验证日期、数据点数、异常情况和处理结果。

### Kafka 命令示例

以下 Bash 示例在 Kafka 客户端和 FleetGuard 间转发新消息。将 `FLEET_KAFKA_CONFIG` 指向本机上由团队授权的 `kcat` 配置文件，配置中填写实际 broker、认证机制、证书和权限。`FLEET_KAFKA_TOPIC` 设置为团队输出 Topic。仅订阅原始 Topic 做验证时可将它设为 `quantdps_monitor`。令牌、Kafka 配置及工作区凭据保存在本地或部署环境的密钥管理中。[kcat 用法](https://github.com/edenhill/kcat#examples)

```bash
read -rsp 'FleetGuard 接入令牌: ' FLEET_INGEST_TOKEN
export FLEET_INGEST_TOKEN
export FLEET_INGEST_URL=http://127.0.0.1:3000/api/telemetry
kcat -C -u -F "$FLEET_KAFKA_CONFIG" -t "$FLEET_KAFKA_TOPIC" -o end -f '%s\n' \
  | node scripts/stream-to-fleet.mjs
```

此命令从当前末尾开始，便于观察新的遥测。正式运行时需额外确定消费位点保存和重启补读方案。若工作区输出带 Kafka 封装、消息为多行 JSON 或另有字段映射，先将消息值整理为单行 JSON 后交给接入程序。

也可从 Bash 直接向接收端发送一条测试消息。以下为合成测试，需要在当前终端设置服务器对应的 `FLEET_INGEST_TOKEN`。

```bash
event_time=$(date -u +%Y-%m-%dT%H:%M:%SZ)
curl --fail-with-body http://127.0.0.1:3000/api/telemetry \
  -H "Authorization: Bearer $FLEET_INGEST_TOKEN" \
  -H 'Content-Type: application/json' \
  --data "{\"vehicleId\":\"TRUCK_DEMO\",\"timestamp\":\"$event_time\",\"latitude\":11.89,\"longitude\":75.75,\"speedKmh\":18,\"ignition\":true}"
```

## 演示流程

1. 说明调度员需要知道车辆位置、状态和数据是否仍然新鲜。打开车队总览，指出当前运行模式，点选一辆正在上报的车查看坐标、速度和最近时间。
2. 展示一次状态变化，比如用模拟器样本从行驶切换到怠速。暂时中断该车上报，展示其最后位置和待更新标记。使用合成输入时在画面中说明来源。
3. 在历史轨迹区选择车辆和时间范围，播放实际记录的轨迹点，拖动时间轴并切换速度。最后展示 Condense 数据流和 FleetGuard 历史接收记录，说明此次演示通过了哪一条链路。

## 提交材料

官网要求实时应用处理明确的出行问题，采集、处理、转换和路由均运行在 Condense，使用合成或获授权的数据。队长通过 Discord `#announcements` 置顶的 Google Form 提交。官网列示的截止时间换算为北京时间、台北时间 **2026 年 11 月 30 日 02:29**，如有变动以主办方公告为准。[CONFIGURE 2026 官方页面](https://www.condense.io/configure-2026)

- **源代码及复现资料。** 准备 GitHub 仓库链接、最终提交的完整 SHA（`git rev-parse HEAD`）、README、架构图和工作区部署说明。目前仓库保持私有，评审访问方式及是否要求公开以最终表单和完整规则为准。
- **演示及工作区。** 录制可访问的演示视频，展示 Condense 实时链路及核心操作。为表单准备工作区和管道标识、视频链接，以及表单所要求的许可证和第三方或 AI 使用说明。核对最新表单中的具体字段、时长及权限要求。
- **数据边界。** 建议随代码交付合成样例和运行命令。原始日志、令牌和 Kafka 配置留在团队私有环境。

## 待补资料

- **运行证据**　目前原始样本有 5 辆车、36 条记录和约 17 秒的覆盖范围，其中 9 条与同车其他记录的时间戳冲突。需要持续数据、事件 ID 或序列号、采样间隔、有效的输出 Topic，以及端到端延迟与恢复记录。
- **状态证据**　现有样本均为点火开启。补充熄火停车、长时间怠速、低速行驶和故意断流的样本后可校准状态与过期阈值。
- **基础资料**　需要车辆主数据、车辆与设备映射、数据保留期限及历史查询时间范围。后续若加入 ETA 或派车，还需运输任务、目的地、路线和实际到达时间，以及车辆载重、容量和可用性。
