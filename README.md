# FleetGuard

FleetGuard 是面向车队管理员和调度员的基础工作台，对应 CONFIGURE 2026 的 **Fleet Management and Tracking** 赛题。使用车辆遥测日志查看最新 GPS 位置、运行状态和历史轨迹。[赛题与参赛要求](https://www.condense.io/configure-2026)

## 本地运行

需要 Node.js 22 或更新版本。服务和浏览器页面均使用内置能力，无需安装依赖。

```powershell
node server.mjs
```

打开 [车队工作台](http://127.0.0.1:3000)。默认是合成演示模式，包含行驶、怠速、停车和待更新的示例车辆。点击状态卡或搜索车辆 ID 可以筛选列表，选中车辆后可查看 GPS 位置和最后上报时间。在「历史轨迹与回放」选择车辆及时间范围后载入轨迹，可以拖动时间轴或切换播放速度。位置视图使用 GPS 坐标网格，可离线运行。

```powershell
node --test
```

## 使用 Condense 日志

将导出的 UTF-8 日志放入本地目录，在工作区中运行以下 PowerShell 命令。`FLEET_LOG_DIR` 可以是绝对路径，或相对于启动目录的路径。若只设置 `FLEET_MODE=logs`，目录默认为 `logs`。

```powershell
$env:FLEET_LOG_DIR = '.\logs'
node server.mjs
```

服务默认每 3 秒检查目录中有变化的文件。判断「待更新」使用车辆事件时间，默认达到 30 秒即标记，地图会保留最后已知位置。因此历史导出的车辆会显示为待更新，仍可查询和回放。可以用 `FLEET_REFRESH_MS` 和 `FLEET_STALE_MS` 调整两项间隔。日志目录中现有文件决定可查询的历史范围，移除文件后相应记录会从页面移除。请将原始日志放在 Git 忽略的 `logs/` 目录或仓库之外。

| 扩展名 | 输入格式 |
| --- | --- |
| `.txt`、`.log` | Condense Simulator 的多行 `Telemetry generated for …` 文本，也支持每行一条 JSON |
| `.json` | 单条 JSON 对象或对象数组 |
| `.jsonl`、`.ndjson` | 每行一个 JSON 对象 |

结构化 JSON 支持 Condense v1.0 字段与 FleetGuard 字段。最少需要车辆 ID、带时区的 ISO 8601 事件时间和数值经纬度。速度和点火状态用于状态识别，车型、航向和上报精度为可选字段。以下是合成示例。

```json
{
  "schema_version": "1.0",
  "event_type": "fleet_telemetry",
  "asset_id": "TRUCK_DEMO",
  "timestamp": "2026-11-28T08:00:00.000Z",
  "speed_kmh": 18.4,
  "ignition_on": true,
  "gps": { "latitude": 11.89, "longitude": 75.75, "accuracy_m": 4.0 }
}
```

FleetGuard 对应的字段为 `vehicleId`、`timestamp`、`speedKmh`、`ignition`、`latitude`、`longitude`、`accuracyM`，以及可选的 `vehicleName` 和 `headingDeg`。导入时统一为 UTC，按车辆及事件时间组成轨迹。同车同时间戳保留读取顺序中最后一条有效记录，并分别统计重复记录和数值冲突。无效记录计入拒绝数。每个文件上限为 8 MiB，建议持续写入时轮转文件。

状态规则按以下顺序判断，`2 km/h` 是基础版阈值。

| 状态 | 判定条件 |
| --- | --- |
| 行驶 | 速度达到 2 km/h |
| 停车 | 未判为行驶，且点火为关 |
| 怠速 | 已知速度低于 2 km/h，且点火为开 |
| 未知 | 现有字段不足以确认以上状态 |

## 本地 API

| 请求 | 返回 |
| --- | --- |
| `GET /api/fleet` | 数据模式、服务时间、数据质量统计，以及每辆车的最新有效记录和 `stale` 标记 |
| `GET /api/vehicles/{vehicleId}/track` | 按事件时间升序排列的单车历史轨迹。可选 `start` 与 `end` 查询参数使用带时区的 ISO 8601 时间，包含起止时刻 |

## 持续数据接入与待确认资料

当前链路为「导出日志 → 本地目录 → FleetGuard」。在 Condense 工作区，待验证链路为「Data Simulator `Test_1` → Kafka `quantdps_monitor` → Condense 清洗与转换 → Dashboard」。先确认 `Test_1` 运行后该 Topic 能持续收到新的 `fleet_telemetry` 事件。确认 Topic 权限、消息格式、分区、消费者组、保留期限与重连行为后，可选用授权的 Kafka 消费者将消息连续写入轮转的 NDJSON 文件，或在 Condense 中配置 HTTPS 输出连接器，将处理后的数据推送给后续接收服务。正式参赛需将采集、处理、转换和路由运行在 Condense 上。[Condense 管道文档](https://docs.zeliot.in/condense/condense-app-getting-started/pipelines) · [输出连接器文档](https://docs.zeliot.in/condense/connectors-in-condense/available-connectors) · [官方参赛要求](https://www.condense.io/configure-2026)

1. **持续样本与事件顺序。** 已有样本包含 5 辆车、36 条记录，覆盖约 17 秒，有 9 条同车同时间戳的冲突记录。需要更长时间样本来确认各车上报频率、缺报和恢复情况，以及是否有稳定事件 ID 或序列号用于确定冲突记录的先后顺序。
2. **车辆状态与主数据。** 样本中点火均为开，需补充熄火停车、长时间怠速和状态切换样本并校准阈值。补齐车牌或显示名称、设备与车辆对应关系、车型和在用车清单后，才能识别从未上报的车辆及确认完整车队规模。
3. **历史保留与位置质量。** 确认需要回放的时间跨度、数据保留期限和位置更新时效。为了评估异常位置和断流处理，需要正常驾驶片段与可复现的故障样本。`gps.accuracy_m` 表示设备上报精度，实际定位误差需通过有参考位置的样本验证。
4. **后续业务功能。** ETA 需目的地、计划路线和实际到达时间。车辆调度还需订单、载重或容量、车辆可用性和时间窗。地理围栏需指定区域及进出条件。
