# FleetGuard

[English](README.md) · **简体中文**

FleetGuard 将可信定位、车辆运营监控、调度和燃油感知联运规划集中在同一工作台。3.1 从已发布的 [v3.0](https://github.com/benjaden77/fleetguard-condense-mvp/tree/v3.0) 延伸，应用界面统一使用英文。

## 试用 v3.2 仿真候选版本

统一场景连接五车仿真、联合规划和执行反馈。[v3.2 执行方案与 48 项验收台账](docs/V3.2-EXECUTION.zh-CN.md)包含本地启动、复现实验和 Condense 隔离部署步骤。[v3.1 仍可按原版本下载](https://github.com/benjaden77/fleetguard-condense-mvp/tree/v3.1)。

## 本地启动

使用 Python 3.12 或更新版本。

~~~sh
python server.py
~~~

在浏览器打开 <http://127.0.0.1:3000/>。演示提供模拟遥测，规划场景单独使用五辆车、两个订单和一座中转站。界面会标注哪些值来自上报样本、规划参数或模型估算。

| 工作区 | 操作 |
| --- | --- |
| **Optimization** | 选择订单并点击路线查看详情。比较当前与基准策略或上次修订，切换比较指标并查看车辆、货物和月台甘特图。输入上游延误或低油量事件，查看改派与预计交付时间的变化。 |
| **Fleet overview** | 选择车辆并查看最后一次上报、速度、燃油、发动机、电气和胎压。在地图上跟随单车或查看全车队。有可信路网几何时，可选择道路对齐显示。 |
| **Operations** | 查看六项运营指标、风险构成、告警与行程。可切换车辆、时间范围和健康指标。将鼠标停在曲线采样点上，或用键盘聚焦，可查看实值与时间。 |
| **Dispatch** | 选择已配置的围栏建立任务，打开任务详情查看观测到的抵达与离开阶段。 |
| **Replay** | 选择车辆和时间段并载入轨迹。拖动回放时间轴可查看同步的车辆状态、速度和燃油，也可点击事件跳转到观测位置。 |

## 配置站点和订单

在 Optimization 下选择 **New site**，可以添加仓库、中转站、交付地或待命点。每座新中转站可配置最多八个月台，分别用于装货、卸货或两者。通过 **Vehicle update** 将首程车指定到自定义起点。在 **New order** 中填写起点、转运站、终点、首程车、货重、放行时间与交付期限。求解器会按更新后的网络重新规划。演示中新增路线默认采用明确标注的直线估算，也可配置真实路线服务。

本地和 worker 共用规划服务。可向本地可写运行环境的 `/api/optimization/events` 提交经过鉴权的 POST，也可通过已授权的生产者将事件发往 Kafka 业务 Topic。事件须含 `eventId`。新增站点使用 `site_configured`，新增订单使用 `shipment_created`，车辆待命站点使用带 `siteId` 的 `vehicle_updated`。绝对时间可用 Unix 秒或带时区的 ISO 8601。设置可写的 `FLEET_OPTIMIZATION_STATE_PATH` 可以在重启后保留场景、去重记录、计划和锁定。

在 Operations 打开 **Configure a geofence or route corridor** 可为本地演示添加规则。本地实时模式须设置 `FLEET_GEOGRAPHY_PATH` 并使用已配置的调度鉴权。编辑器支持圆形围栏及路线走廊。既有规则和多边形围栏可用 `FLEET_INTELLIGENCE_CONFIG_JSON` 配置。路线偏离按可信 GPS 点和走廊半宽判定。云端网关继续限制可访问的接口。

## 使用真实道路和遥测

在规划服务设置 `FLEET_ROUTE_PROVIDER=ors` 并配置 `FLEET_ORS_API_KEY`。使用实时场景时设置 `FLEET_OPTIMIZATION_MODE=live`，并提供 `FLEET_OPTIMIZATION_SCENARIO` 或 `FLEET_OPTIMIZATION_SCENARIO_JSON`。为分配到场景的车辆配置保守的统一 `vehicleProfile`，包括长宽高、总重、轴重、危化品标记及正值的单位里程燃油模型 `fuelLitersPer100Km`。路由请求会传送站点经纬度。本地验收使用受控路由响应，真实调用需要 HeiGIT 的 API 密钥。[OpenRouteService 重卡路由选项](https://giscience.github.io/openrouteservice/api-reference/endpoints/directions/routing-options)

当精度足够且候选道路无歧义时，地图可显示单独的道路对齐位置。原始坐标仍可查看，GPS 质量判定、围栏和行程仍使用原始上报。道路油耗按行驶方向、车型和 UTC 时段统计近期可信样本。地图分别显示估算燃油率（L/100 km）、遥测覆盖率和回退模型。有数据的路段也会出现在 API 输出中。

实时规划用名单中车辆的可信遥测更新剩余燃油及已出发首程的 ETA。油量越过储备阈值时可触发改派。运营可用性及指定站点由业务事件维护。默认演示中的遥测与固定规划时钟各自独立。

## Condense 部署

~~~sh
docker build -f condense/Dockerfile -t fleetguard-transform:v3.1 .
docker build -f cloud/Dockerfile -t fleetguard-dashboard:v3.1 .
~~~

使用四个不同且已授权的 Kafka Topic，worker 和看板使用独立消费组。

| 组件 | 配置 |
| --- | --- |
| worker | `KAFKA_INPUT_TOPIC` 接原始遥测，`KAFKA_OUTPUT_TOPIC` 写归一化遥测，`KAFKA_OPTIMIZATION_EVENT_TOPIC` 接业务事件，`KAFKA_OPTIMIZATION_RESULT_TOPIC` 输出规划快照。 |
| 看板 | `KAFKA_INPUT_TOPIC` 接归一化遥测，`KAFKA_OPTIMIZATION_RESULT_TOPIC` 接规划快照。使用 `FLEET_OPTIMIZATION_TOKEN` 或 `FLEET_DISPATCH_TOKEN` 保护工作区。托管看板上的规划快照为只读。 |
| 两者 | `KAFKA_BROKERS`、`KAFKA_GROUP_ID`、`KAFKA_USERNAME`、`KAFKA_PASSWORD`、`KAFKA_SASL_MECHANISM`，可选 `KAFKA_CA_BASE64`。默认协议为 `SASL_SSL`。只有在获批准的专用网络且 Broker 要求 SCRAM 时才设置 `KAFKA_SECURITY_PROTOCOL=SASL_PLAINTEXT`。 |
| 子路径部署 | 在对外服务的网关设置 `FLEET_PUBLIC_BASE_PATH=/condense/fleet`，访问时保留末尾斜杠。静态资源和 API 会使用配置的路径前缀。 |
| 本地界面对接既有云部署 | 将 `FLEET_CLOUD_URL` 设置为部署的 HTTPS 基址，运行 `python cloud_view.py`。可查看的数据及可写功能取决于上游服务的能力与权限。 |

访问令牌保留在当前页面会话，选择 **Lock workspace** 可清除。worker 收到写入确认后提交输入偏移。发布测试包括本地传输配置和子路径访问。[Condense 基线配置](docs/CONDENSE-P0.md)

## 验证和复现

~~~sh
python -m pip install -r condense/requirements.txt
python -m unittest discover -s tests -v
python -m scripts.validate_p0 --vehicles 1000 --samples 20
python -m scripts.benchmark --json
python -m scripts.verify_optimization_stream
~~~

基准实验在相同的 24 组种子场景对比五种策略。流式验收通过本机回环 Broker 驱动现有 Kafka 客户端、worker、看板消费者和 HTTP 服务，核对低油量触发的规划更新与两个消费组的偏移提交。3.1 包含本仓库可验证的共享 Kafka 传输配置。复现单独托管的 Worker 3.0.3 构建和 Broker 实际行为需要对应的版本化源码或镜像，以及沙盒权限。

[57 项逐项核对清单](docs/V3.1-CHECKLIST.md)记录了验证范围和外部环境依赖。代码采用 [MIT 许可](LICENSE)。
