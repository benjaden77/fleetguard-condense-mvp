# FleetGuard

FleetGuard 是面向车队管理员和调度员的实时追踪工作台，对应 CONFIGURE 2026 的 **Fleet Management and Tracking** 赛题。持续接收车辆遥测，在 GPS 视图查看最新位置、车辆运行状态和历史轨迹。部署步骤、数据流图和演示流程见 [参赛交付说明](docs/SUBMISSION.md)。[赛题与参赛要求](https://www.condense.io/configure-2026)

## 实时模式

需要 Node.js 22 或更新版本，无需安装项目依赖。在 PowerShell 7.1+ 中运行以下命令，输入至少 24 字符且无空白的私有令牌。令牌用于授权遥测写入，应由接收服务和接入程序共用。

```powershell
$env:FLEET_MODE = 'live'
$env:FLEET_LOG_DIR = '.\logs'
$env:FLEET_INGEST_TOKEN = Read-Host '输入实时接入令牌' -MaskInput
node server.mjs
```

打开 [车队工作台](http://127.0.0.1:3000)。实时模式等待遥测源上报，每条接收记录写入本地 JSONL 文件供查询和回放，默认每 3 秒刷新视图。点击状态卡或搜索车辆 ID 可筛选列表，选中车辆后可查看 GPS 位置和最后上报时间。在「历史轨迹与回放」选择车辆及时间范围后载入轨迹，可以拖动时间轴或切换播放速度。位置视图使用 GPS 坐标网格。

在另一窗口输入同一令牌并启动合成数据流，观察车辆随新消息更新。按 `Ctrl+C` 停止数据流。

```powershell
$env:FLEET_INGEST_TOKEN = Read-Host '输入实时接入令牌' -MaskInput
node scripts/stream-to-fleet.mjs --demo
```

也可以手动发送一条带当前时间的合成遥测，工作台会在下一次刷新后显示 `TRUCK_DEMO`。

```powershell
$token = Read-Host '输入实时接入令牌' -MaskInput
$event = @{
  schema_version = '1.0'
  event_type = 'fleet_telemetry'
  asset_id = 'TRUCK_DEMO'
  timestamp = [DateTimeOffset]::UtcNow.ToString('yyyy-MM-ddTHH:mm:ss.fffZ')
  gps = @{ latitude = 11.89; longitude = 75.75; accuracy_m = 4.0 }
  speed_kmh = 18.4
  ignition_on = $true
} | ConvertTo-Json -Depth 4
Invoke-RestMethod 'http://127.0.0.1:3000/api/telemetry' -Method Post `
  -Headers @{ Authorization = "Bearer $token" } -ContentType 'application/json' -Body $event
```

去掉 `--demo` 后，`node scripts/stream-to-fleet.mjs` 从标准输入持续读取 UTF-8 NDJSON，并转发到写入接口。它使用 `FLEET_INGEST_TOKEN` 和 `FLEET_INGEST_URL`，后者默认是 `http://127.0.0.1:3000/api/telemetry`。Kafka 联调命令见 [部署与演示](docs/SUBMISSION.md)。

## 离线演示与日志回放

在 PowerShell 或 Bash 中可以显式启动 `demo` 模式，使用合成的行驶、怠速、停车和待更新示例车辆。初次启动且未设置模式、日志目录和写入令牌时，默认使用合成演示。

```powershell
$env:FLEET_MODE = 'demo'
node server.mjs
```

```powershell
node --test
```

### 导入既有日志

将导出的 UTF-8 日志放入 `logs/` 或其他本地目录。`FLEET_LOG_DIR` 支持绝对路径和相对于启动目录的路径，默认是 `logs`。

```powershell
$env:FLEET_MODE = 'logs'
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
| `GET /api/fleet` | 数据模式、服务时间、数据质量统计，以及每辆车的最新有效记录和 `stale` 标记。实时模式另返回当前进程收到的记录数和最后接收时间 |
| `GET /api/vehicles/{vehicleId}/track` | 按事件时间升序排列的单车历史轨迹。可选 `start` 与 `end` 查询参数使用带时区的 ISO 8601 时间，包含起止时刻 |
| `POST /api/telemetry` | 实时模式的写入接口。使用 `Authorization: Bearer …`，发送 `application/json` 格式的单条对象或对象数组。每批最多 500 条和 256 KiB，写入完成后返回 `202`、接收条数及接收时间 |

## 持续数据接入与待确认资料

本版本提供实时接收接口、本地持久化、查询和回放。Condense 工作区还需完成 `Test_1` 持续发布到 `quantdps_monitor`、平台内处理以及输出到 FleetGuard 的联调。正式参赛需将采集、处理、转换和路由运行在 Condense 上。[部署与演示](docs/SUBMISSION.md) · [官方参赛要求](https://www.condense.io/configure-2026)

1. **持续样本与事件顺序。** 已有样本包含 5 辆车、36 条记录，覆盖约 17 秒，有 9 条同车同时间戳的冲突记录。需要更长时间样本来确认各车上报频率、缺报和恢复情况，以及是否有稳定事件 ID 或序列号用于确定冲突记录的先后顺序。
2. **车辆状态与主数据。** 样本中点火均为开，需补充熄火停车、长时间怠速和状态切换样本并校准阈值。补齐车牌或显示名称、设备与车辆对应关系、车型和在用车清单后，才能识别从未上报的车辆及确认完整车队规模。
3. **历史保留与位置质量。** 确认需要回放的时间跨度、数据保留期限和位置更新时效。为了评估异常位置和断流处理，需要正常驾驶片段与可复现的故障样本。`gps.accuracy_m` 表示设备上报精度，实际定位误差需通过有参考位置的样本验证。
4. **后续业务功能。** ETA 需目的地、计划路线和实际到达时间。车辆调度还需订单、载重或容量、车辆可用性和时间窗。地理围栏需指定区域及进出条件。
