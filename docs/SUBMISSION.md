# FleetGuard 参赛交付说明

FleetGuard 帮车队管理员在同一页面确认车辆的位置、运行状态和上报时效，再按时间回看行程。Python 本地服务提供实时接收接口、GPS 视图和历史回放。Condense 的转换也使用 Python，与本地服务共用遥测校验和字段转换。

QuantDPS 工作区已创建 Python 应用草稿 `fleetguard-telemetry-py`。转换器源码与构建文件随项目交付，Condense 上的构建、发布和向看板送达待验证。

## 数据流

```mermaid
flowchart LR
  subgraph condense[Condense QuantDPS 工作区]
    sim[Data Simulator Test_1] --> raw[Kafka quantdps_monitor]
    raw -.-> transform[Python 自定义转换]
    transform -.-> output[团队输出 Topic]
  end
  subgraph fleet[FleetGuard 实时模式]
    ingest[HTTP POST 接收] --> history[(JSONL 历史)]
    history --> queries[最新位置与轨迹查询]
    queries --> dashboard[GPS 视图 · 车辆状态 · 历史回放]
  end
  output -. HTTPS 输出或接入程序 .-> ingest
  test[本地合成遥测] --> ingest
```

实线表示已观察到的源配置与可运行的本地接收流程。虚线表示尚待端到端验证的连接。历史日志 `logs` 模式和合成 `demo` 模式可按 [README](../README.md) 独立复现。

## 在 Condense 联调

在 QuantDPS 工作区已确认 Data Simulator `Test_1` 显示 `Running`，输出配置为 `quantdps_monitor`，实时预览出现新的 `fleet_telemetry` v1.0 事件。Python 转换正在准备部署，输出消息和 FleetGuard 页面尚待联调。

1. 在工作区确认 Kafka broker、认证机制、源 Topic 读权限、团队消费组权限和独立输出 Topic 写权限。转换的输入使用 `quantdps_monitor`，输出使用团队已有且获准写入的 Topic。
2. 在 Condense **Applications** 从团队授权的 Git 仓库和分支创建 **Custom Transform**。把仓库根目录设为 Docker 构建上下文，并指定 `condense/Dockerfile`。若界面只接受根目录的 `Dockerfile`，复制该文件到工作区项目根目录，并保留 `condense/worker.py`、`condense/requirements.txt`、`fleetguard/__init__.py` 和 `fleetguard/telemetry.py` 的原目录结构。从仓库根目录复核镜像构建命令如下。[Condense Applications](https://docs.zeliot.in/condense/condense-app-getting-started/applications)

   ```bash
   docker build -f condense/Dockerfile -t fleetguard-transform .
   ```

3. 在 Condense 配置下面的运行环境变量。敏感值使用工作区的密钥配置。执行 **Build Application**，成功后由有权限的成员 **Publish Application**，再从管道编辑器 **Add Transform → Custom** 选已发布的版本部署。部署参数需要与实际 Kafka Topic 匹配。[Condense 管道配置](https://docs.zeliot.in/condense/condense-app-getting-started/pipelines)
4. 在团队输出 Topic 的消息预览中确认新记录不断出现，检视 `vehicleId`、`timestamp`、`latitude`、`longitude` 和可用的车速、点火、航向与上报精度。工作进程仅记录处理计数和简要错误。有效记录在输出 broker 确认后才提交输入位点。重启后可能重投，FleetGuard 会按车辆及事件时间合并记录。
5. 按 [README 的实时模式](../README.md#实时模式) 启动 FleetGuard。若工作区可用的 HTTPS 输出连接器接受 JSON 消息值和 `Authorization: Bearer …` 请求头，将输出指向可达的 HTTPS 接收地址。本地服务绑定 `127.0.0.1`，远程调用需要能够访问该服务的团队 HTTPS 入口。也可以从获准访问团队 Kafka 的机器运行下一节命令。[Condense 输出连接器](https://docs.zeliot.in/condense/condense-app-getting-started/connectors)
6. 用模拟器新事件验证页面出现车辆且事件时间持续更新。暂停上报，等待车辆达到过期阈值，再恢复上报。载入一段轨迹并检查时间顺序。重启 FleetGuard 后用同一个日志目录确认历史仍可查询。记录工作区、管道版本、输出 Topic、验证时间和接收结果。

| 环境变量 | 部署值 |
| --- | --- |
| `KAFKA_BROKERS` | 团队 Kafka broker 地址，多个地址用逗号分隔 |
| `KAFKA_INPUT_TOPIC` | `quantdps_monitor` |
| `KAFKA_OUTPUT_TOPIC` | 团队有写权限的现有输出 Topic，须与输入不同 |
| `KAFKA_GROUP_ID` | 团队为此转换分配的消费组 |
| `KAFKA_SASL_MECHANISM` | 与团队配置一致的 `PLAIN`、`SCRAM-SHA-256` 或 `SCRAM-SHA-512` |
| `KAFKA_USERNAME`、`KAFKA_PASSWORD` | 工作区密钥配置中的 Kafka 用户和密码 |
| `KAFKA_CA_BASE64` | 可选。自签或私有 CA 时，使用 Base64 编码的 PEM CA 证书 |
| `KAFKA_OFFSET_RESET` | 可选。新消费组默认 `latest`，从可用历史开始时设为 `earliest` |

转换使用 Python 3.12 和固定版本的 Confluent Kafka 客户端。Kafka 连接使用 `SASL_SSL`，验证证书及 broker 主机名。[Confluent Kafka 客户端配置](https://docs.confluent.io/platform/current/clients/librdkafka/html/md_CONFIGURATION.html)

### Kafka 命令示例

以下 Bash 示例在 Kafka 客户端和 FleetGuard 间转发新消息。将 `FLEET_KAFKA_CONFIG` 指向本机上由团队授权的 `kcat` 配置文件，配置中填写实际 broker、认证机制、证书和权限。`FLEET_KAFKA_TOPIC` 设置为团队输出 Topic。仅订阅原始 Topic 做验证时可将它设为 `quantdps_monitor`。令牌、Kafka 配置及工作区凭据保存在本地或部署环境的密钥管理中。[kcat 用法](https://github.com/edenhill/kcat#examples)

```bash
read -rsp 'FleetGuard 接入令牌: ' FLEET_INGEST_TOKEN
export FLEET_INGEST_TOKEN
export FLEET_INGEST_URL=http://127.0.0.1:3000/api/telemetry
kcat -C -u -F "$FLEET_KAFKA_CONFIG" -t "$FLEET_KAFKA_TOPIC" -o end -f '%s\n' \
  | python -m scripts.stream_to_fleet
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

- **运行证据**　目前原始样本有 5 辆车、36 条记录和约 17 秒的覆盖范围，其中 9 条与同车其他记录的时间戳冲突。需确认事件 ID 或序列号、采样间隔和团队输出 Topic，并在联调后记录端到端延迟与恢复表现。
- **状态证据**　现有样本均为点火开启。补充熄火停车、长时间怠速、低速行驶和故意断流的样本后可校准状态与过期阈值。
- **基础资料**　需要车辆主数据、车辆与设备映射、数据保留期限及历史查询时间范围。后续若加入 ETA 或派车，还需运输任务、目的地、路线和实际到达时间，以及车辆载重、容量和可用性。
