# FleetGuard v1.0 参赛交付记录

当前 v3.2 的评审入口见 [README](../README.md) 和 [提交材料清单](submission/REVIEW-CHECKLIST.md)。以下保留 v1.0 的部署与验收记录。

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

从 [Condense 工作区](https://app.condense.io/home)进入 **QuantDPS**。已有 Data Simulator `Test_1` 和 Python 应用草稿 `fleetguard-telemetry-py`。部署前从此 GitHub 仓库下载源码 ZIP 并解压，或打开已有的本地仓库。需要团队 Kafka 连接资料、输入 Topic 读权限、输出 Topic 写权限和消费组权限。

### 1. 验证输入 Topic

1. 进入 **Pipelines → Test_1 → Logs**，在 **Preview Logs** 点播放。确认出现带近期 `timestamp` 的 `fleet_telemetry` v1.0 遥测。在 **Environment Variables** 确认 **Output Topic** 是 `quantdps_monitor`。
2. 打开 [Kafka Messaging](https://kafka-sandbox.condense.io/kafka/messages)，切到 **Live subscription**。选择 `quantdps_monitor`，填写团队允许的独立预览消费组，例如 `quantdps_fleetguard_preview`，然后点 **Subscribe**。看到消息计数增加并且事件时间变化，输入端即通过。预览完成后点 **Unsubscribe**。

已看到 `Test_1` 显示 **Running**、日志生成新事件，且 Kafka 列表中有 `quantdps_monitor` 和 `quantdps_version_1`。检查时 `quantdps_monitor` 的实时订阅显示 0 条，因此仍需验证模拟器向 Kafka 持续送达。若预览一直为 0，请核对当前 Kafka 集群与模拟器连接的是同一 broker，确认输出 Topic 和消费组权限，再查看模拟器是否有发布错误。

### 2. 上传 Python 转换器

进入 **Applications → In Drafts → `fleetguard-telemetry-py`**。在左侧 **Explorer** 操作，把仓库中的五个文件上传到对应位置。

| Condense Explorer 的上传位置 | 在本机选择的仓库文件 |
| --- | --- |
| `WORKSPACE` 根目录 | [`condense/Dockerfile`](../condense/Dockerfile) |
| `WORKSPACE/condense/` | [`condense/worker.py`](../condense/worker.py)、[`condense/requirements.txt`](../condense/requirements.txt) |
| `WORKSPACE/fleetguard/` | [`fleetguard/__init__.py`](../fleetguard/__init__.py)、[`fleetguard/telemetry.py`](../fleetguard/telemetry.py) |

1. 右键 **Explorer** 中工作区的空白处，选择 **Upload…**，在文件选择器中打开 `condense/Dockerfile`。
2. 在 `WORKSPACE` 下通过 **New Folder…** 创建 `condense` 和 `fleetguard`。分别右键两个目录，选择 **Upload…** 上传表中的文件。
3. 展开左侧文件树核对上表中的五个文件。根目录的文件名应为 **`Dockerfile`**。只在编辑器标签页里看到文件时，回到 **Explorer → Upload…** 导入工作区。

### 3. 配置、构建和部署

在草稿的 **Add Variables** 声明下表的运行环境变量，在部署表单中填写实际值。密码等敏感值存入 Condense 的密钥配置。输出可选团队已授权写入的 `quantdps_version_1`，请先确认它用于本次转换并允许写入。

| 环境变量 | 部署值 |
| --- | --- |
| `KAFKA_BROKERS` | 团队 Kafka broker 地址，多个地址用逗号分隔 |
| `KAFKA_INPUT_TOPIC` | `quantdps_monitor` |
| `KAFKA_OUTPUT_TOPIC` | 团队有写权限的现有输出 Topic，须与输入不同 |
| `KAFKA_GROUP_ID` | 团队给转换器授权的独立消费组，例如 `quantdps_fleetguard_transform` |
| `KAFKA_SASL_MECHANISM` | 与团队配置一致的 `PLAIN`、`SCRAM-SHA-256` 或 `SCRAM-SHA-512` |
| `KAFKA_USERNAME`、`KAFKA_PASSWORD` | 工作区密钥配置中的 Kafka 用户和密码 |
| `KAFKA_CA_BASE64` | 可选。自签或私有 CA 时，使用 Base64 编码的 PEM CA 证书 |
| `KAFKA_OFFSET_RESET` | 可选。新消费组默认 `latest`，从可用历史开始时设为 `earliest` |

转换使用 Python 3.12 和固定版本的 Confluent Kafka 客户端。Kafka 连接使用 `SASL_SSL`，验证证书及 broker 主机名。[Confluent Kafka 客户端配置](https://docs.confluent.io/platform/current/clients/librdkafka/html/md_CONFIGURATION.html)

1. 在编辑器右上角进入 **Publish Application**，按向导完成镜像构建。被要求填写名称和版本时，可用 `fleetguard-telemetry` 和 `0.1.0`。在构建日志确认镜像成功生成。
2. 发布类型选 **Custom Transform**。如果发布操作不可用，请确认当前工作区角色为 **Admin** 或 **Maintainer**。[Condense 应用发布文档](https://docs.zeliot.in/condense/condense-app-getting-started/applications)
3. 回到 **Pipelines → Add → Transform → Custom**，选已发布的版本，核对实际环境变量后部署。打开转换节点的日志，检查是否出现 `Routed telemetry events`。[Condense 管道文档](https://docs.zeliot.in/condense/condense-app-getting-started/pipelines)
4. 再进 **Kafka Messaging → Live subscription**，订阅输出 Topic。看到新的 `vehicleId`、`timestamp`、`latitude`、`longitude` 即通过转换验收。有效记录在输出 broker 确认后才提交输入位点。重投记录会在 FleetGuard 按车辆及事件时间合并。

从本地仓库根目录复核镜像时，可运行 `docker build -f condense/Dockerfile -t fleetguard-transform .`。在 Condense 构建时，工作区根目录需有 `Dockerfile`。

### 4. 将输出接到 FleetGuard 看板

在本机打开 PowerShell 7.1+，进入仓库根目录，启动 Python 接收服务。接入令牌可用 `python -c "import secrets; print(secrets.token_hex(32))"` 生成一次。两个终端输入同一令牌。

```powershell
$env:FLEET_MODE = 'live'
$env:FLEET_LOG_DIR = '.\logs\condense'
$env:FLEET_INGEST_TOKEN = Read-Host '输入本地接入令牌' -MaskInput
python server.py
```

另开一个 PowerShell 窗口并进入同一仓库目录。本机应能运行 `kcat -V`，并持有团队授权读取输出 Topic 的 Kafka 客户端配置文件。

```powershell
$env:FLEET_INGEST_TOKEN = Read-Host '输入与服务端相同的接入令牌' -MaskInput
$env:FLEET_KAFKA_CONFIG = Read-Host '输入本机 kcat 配置文件路径'
$env:FLEET_KAFKA_TOPIC = Read-Host '输入已部署的输出 Topic'
$env:FLEET_INGEST_URL = 'http://127.0.0.1:3000/api/telemetry'
kcat -C -u -F "$env:FLEET_KAFKA_CONFIG" -t "$env:FLEET_KAFKA_TOPIC" -o end -f '%s\n' |
    python -m scripts.stream_to_fleet
```

打开[车队看板](http://127.0.0.1:3000)，确认 **本次接收** 数字持续增加，随后选择一辆车载入近期轨迹。演示时可用暂停上报和恢复上报验证 **待更新** 提示。记录工作区、转换器版本、输出 Topic 和验证时间。用 `--demo` 验证的范围是本地接收与回放。

如果团队已有 Condense 可访问的 HTTPS 接收端，也可通过工作区的 HTTPS 输出连接器向 `/api/telemetry` 发送 JSON 和 `Authorization: Bearer …` 请求头。本地的 `127.0.0.1` 由本机转发命令使用。[Condense 输出连接器文档](https://docs.zeliot.in/condense/condense-app-getting-started/connectors)

### 常见卡点

| 看到的现象 | 先检查 |
| --- | --- |
| 构建日志显示 `COPY ... not found` | 根目录的 `Dockerfile` 和两个子目录中的四个文件是否出现在 Explorer |
| Kafka 显示认证或授权错误 | Broker 地址、认证机制、证书及输入读、输出写、消费组权限。Broker 地址来自团队 Kafka 连接配置 |
| 新消费组订阅后暂时没有消息 | 默认从最新位点等待新事件，先确认 `Test_1` 仍在产生数据。`earliest` 仅用于没有已提交位点的消费组 |
| 输出 Topic 有消息，看板接收仍为 0 | 确认 `FLEET_MODE=live`、令牌一致、转发使用输出 Topic。接口返回 `202` 表示已经写入 |

### Bash 命令示例

以下 Bash 示例在 Kafka 客户端和 FleetGuard 间转发新消息。将 `FLEET_KAFKA_CONFIG` 指向本机上由团队授权的 `kcat` 配置文件，配置中填写实际 broker、认证机制、证书和权限。`FLEET_KAFKA_TOPIC` 设置为团队输出 Topic。仅订阅原始 Topic 做验证时可将它设为 `quantdps_monitor`。令牌、Kafka 配置及工作区凭据保存在本地或部署环境的密钥管理中。[kcat 用法](https://github.com/edenhill/kcat#examples)

```bash
read -rsp 'FleetGuard 接入令牌: ' FLEET_INGEST_TOKEN
printf '\n'
read -rp '本机 kcat 配置文件路径: ' FLEET_KAFKA_CONFIG
read -rp '已部署的输出 Topic: ' FLEET_KAFKA_TOPIC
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
