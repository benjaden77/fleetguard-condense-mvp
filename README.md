# FleetGuard v3.0 · 燃油感知联运调度

FleetGuard 为中转订单联合选择路线、车辆、出发时刻和月台。当较慢的节油路线可以消化在中转余量内，系统比较它的预计全程成本和交付时间。遇到上游延误、接驳车燃油不足或月台不可用时，系统重新求解，并保留前后方案。

新版从 **v2.1** 延伸。参赛演示聚焦一个中转站、五辆车和两个订单。原有可信定位、地图、轨迹及调度仍可从导航访问。[v2.1 调度说明](docs/DISPATCH.md)

## 本机运行

使用 Python 3.12 或更新版本，打开 <http://127.0.0.1:3000/>。

~~~sh
python server.py
~~~

1. 保持首单 `ORDER_001`，核对 `A-B-ECO`、接驳车 `TRUCK_003`、10 分钟受保护的中转余量与交付 ETA。
2. 切换四组对照策略，比较路线、月台、油耗、等待及交付结果。地图可切换到单位里程油耗图层。
3. 在「规划变更」中给首单输入上游延误 12 分钟。首单切回 `A-B-FAST`，模拟交付 ETA 保持相同。
4. 将 `TRUCK_003` 的剩余燃油改成 3%。系统改派接驳车，并记录调整前后方案。
5. 可锁定首单，再触发资源变化核对锁定效果。已锁定安排若违反新约束会显示原因，由调度员处理。

[本机运行演示，约 40 秒](docs/demo-v3.0.mp4)

## 实际做法

| 模块 | 实现 |
| --- | --- |
| 数据 | 复用遥测归一化、GPS 质量和旧日志接口。保留油耗率、剩余油量、里程和车辆类型。演示场景配置在 `fleetguard/planning_demo.json` |
| 道路和油耗 | 路线候选带距离、通行时间、车限证据和几何。对连续可信油耗率做梯形积分。油箱容量 × 油量百分比得到剩余升数。道路样本按方向、车型和 UTC 时段累积，样本不足时使用显式标注的基准 |
| 联合求解 | 在候选集合内确定入程、空驶、出程、接驳车、订单顺序和月台安排。检查载重、燃油储备、车限、交付期限、车辆和月台冲突及计划锁定。耗尽搜索预算时，结果标识搜索受限 |
| ETA 与重规划 | 从货物就绪、接驳行驶时间及缓冲反推出发时刻。路线特定的不确定时间进入 ETA。遥测更新按最小间隔及变化门槛触发，燃油越过可行性阈值可立即重算 |
| 看板 | 候选与推荐路线、油耗图层、订单录入、接驳时间轴、前后方案及对照指标归入同一工作页面 |
| 流处理 | Condense worker 消费原始遥测和业务事件，运行同一求解器。看板消费者读取归一化遥测及优化结果，输出确认后才提交输入偏移 |

`货物就绪 = max(入程到站, 可卸货时刻) + 卸货时长`。`开始装货 = max(货物就绪, 接驳车到站, 可装货时刻)`。分别减去货物就绪或接驳车到站时刻，即得到两类等待。成本计入载货、空驶和可配置的怠速燃油。目标权重在 `policy` 中配置。

`GET /api/optimization` 读取方案，`POST /api/optimization/events` 输入事件。支持 `shipment_created`、`inbound_started`、`inbound_eta_updated`、`vehicle_updated`、`dock_updated`、`cargo_ready` 和 `plan_locked`。用 `eventId` 去重。外部场景和业务事件时间用带时区的 ISO 8601 或绝对 Unix 秒。内置演示文件使用相对于固定起点的分钟数。

### 路线数据

演示使用合成路线参数和 OpenStreetMap 底图。真实 HGV 路由可设置 `FLEET_ROUTE_PROVIDER=ors` 和 `FLEET_ORS_API_KEY`。在场景 `vehicleProfile` 中填写高度、宽度、长度、总重、轴重和危化品布尔值，也可配置载货上限和基础油耗。按相同受限车型编组，并使用保守的共同限制集。外部请求使用已配置的站点坐标。车限结果基于地图和所给车型。演示回退按未知车限标注。真实 HGV 接口已用模拟响应测试，在线验收需要 ORS 凭证。[OpenRouteService 路由选项](https://giscience.github.io/openrouteservice/api-reference/endpoints/directions/routing-options)

## 数据流与部署

~~~mermaid
flowchart LR
    T[原始车辆遥测] --> I[Kafka 遥测输入]
    B[订单 车辆 月台事件] --> E[Kafka 业务输入]
    I --> W[Condense Python worker]
    E --> W
    W --> Q[可信定位 燃油积分 道路成本]
    Q --> P[联合求解 版本与锁定]
    W --> N[Kafka 归一化遥测]
    P --> R[Kafka 优化结果]
    N --> D[看板消费者 HTTP API]
    R --> D
    D --> L[Leaflet 路线图 接驳时间轴 策略比较]
~~~

~~~sh
docker build -f condense/Dockerfile -t fleetguard-transform:v3.0 .
docker build -f cloud/Dockerfile -t fleetguard-dashboard:v3.0 .
~~~

使用已经授权且互不相同的 Topic，以及两个独立消费组。连接沿用 [Condense TLS/SASL 配置](docs/CONDENSE-P0.md)。

| 位置 | 配置 |
| --- | --- |
| worker | `KAFKA_INPUT_TOPIC` 接原始遥测，`KAFKA_OUTPUT_TOPIC` 写归一化遥测 |
| worker | `KAFKA_OPTIMIZATION_EVENT_TOPIC` 接业务事件，`KAFKA_OPTIMIZATION_RESULT_TOPIC` 写优化结果 |
| worker | `FLEET_OPTIMIZATION_MODE=demo` 启动内置演示。回放可设 `FLEET_INTELLIGENCE_CLOCK=event`。合法真实输入使用 `live` 加 `FLEET_OPTIMIZATION_SCENARIO` 文件或 `FLEET_OPTIMIZATION_SCENARIO_JSON` |
| worker | `FLEET_OPTIMIZATION_STATE_PATH` 指向持久可写路径，用于保留计划、锁定与业务事件去重记录 |
| 看板 | `KAFKA_INPUT_TOPIC` 接归一化遥测，`KAFKA_OPTIMIZATION_RESULT_TOPIC` 接优化结果。真实数据看板用 `FLEET_OPTIMIZATION_TOKEN` 控制读取。业务事件由已授权的 Kafka 发布者输入 |
| 验收 | 追踪一条原始遥测和一条带 `eventId` 的业务输入，核对 `optimization_result`、对应的看板计划和两个消费组的已提交偏移 |

## 复现实验

~~~sh
python -m pip install -r condense/requirements.txt
python -m unittest discover -s tests -v
python -m scripts.benchmark --json
python -m scripts.scenario_simulator --scenario inbound_delay --stream business --seed 7
python -m scripts.verify_optimization_stream
~~~

模拟器向标准输出写 NDJSON，可选业务事件、遥测或两者。流式验收以本机回环的 mock Kafka broker 驱动实际 worker、Kafka 客户端、看板消费者和 HTTP API。本机观察到低油量事件传到看板后，方案从版本 1 更新至 2，且两个消费组的偏移均已提交。

对照使用 7、18、29 三个种子和八类场景。包括正常运输、上游延误、低油量、接驳车停用、月台占用、多订单竞争、节油余量和 ETA 误差。每组策略使用同一份场景输入。

| 策略 | 完整可行场景 | 准时订单 / 请求 |
| --- | ---: | ---: |
| 最快路线＋固定调度 | 7 / 24 | 14 / 51 |
| 节油路线＋固定调度 | 3 / 24 | 6 / 51 |
| 最快路线＋动态调度 | 13 / 24 | 26 / 51 |
| 节油路线＋独立动态调度 | 3 / 24 | 6 / 51 |
| FleetGuard 联合优化 | 16 / 24 | 35 / 51 |

默认场景的联合路线模型估算耗油 **61.12 L**，最快路线＋固定调度为 **81.33 L**，相差 **20.21 L（24.85%）**。在联合方案与节油＋独立调度都可行的三轮中，两者预计耗油接近，独立调度的平均模型成本低约 3.90。单次本机实测求解 P95 约 **530 ms**，统计口径不含外部路由、Kafka 和浏览器。结果是仿真估算，全量细目可由命令复现。

## 对照原规划验收

| 阶段 | 交付及验证范围 |
| --- | --- |
| 0 · 4 项 | v2.1 基线、既有 Condense 接入、Leaflet 和车辆轨迹通过回归；保留旧 Git 引用 |
| 1 · 5 项 | 油量油耗和里程字段、车辆资源、运输订单、装卸资源、可重复业务模拟 |
| 2 · 5 项 | HGV 路由接口、距离和通行时间、燃油积分、储备可行性、基础油耗模型。在线 HGV 路由待凭证 |
| 3 · 7 项 | 货物就绪、余量、双方等待、出发、组合分配、硬约束和最低成本可行解 |
| 4 · 6 项 | ETA、延误、车辆/月台事件、动态重规划与锁定、Condense worker 集成。已完成本机流式验收 |
| 5 · 6 项 | 原地图、候选及推荐路线、订单、时间轴、指标和变更解释 |
| 6 · 4 项 | 道路增量统计、油耗图层、样本覆盖和回退、不确定时间及缓冲 |
| 7 · 9 项 | 五策略、扰动、仿真实测、README、真实数据流图、本机演示视频、MIT 与 Git 版本。托管 Condense 实跑与对应 Pipeline 截图待隔离资源，赛事门户正式提交另行完成 |

<details>
<summary>展开 46 项核对清单</summary>

**阶段 0 · 既有能力**

- [x] 保留 Condense 遥测接入，回归既有消息格式。
- [x] 保留 Leaflet 地图。
- [x] 保留车辆状态与历史轨迹。
- [x] 以 v2.1 为基线并复跑 P0 验收。

**阶段 1 · 数据和资源**

- [x] 归一化油量、油耗率与里程。
- [x] 建模车辆类型、载重、燃油、位置与可用性。
- [x] 建模运输订单、放行与交付期限。
- [x] 建模中转站、月台与装卸时间。
- [x] 提供可按种子复现的遥测和业务事件模拟器。

**阶段 2 · 路线和能耗**

- [ ] 对真实 HGV 路由做在线验收。已实现接口、车限与回退，模拟响应测试通过，在线验收待 ORS 凭证。
- [x] 提供候选路线距离、通行时间和几何。
- [x] 对可信油耗率做积分并记录观测覆盖。
- [x] 计算剩余燃油并检查储备可行性。
- [x] 提供有来源标注的基础油耗模型。

**阶段 3 · 联合优化**

- [x] 推算货物就绪时间。
- [x] 计算可用于节油的中转余量。
- [x] 分别计算货物和车辆等待。
- [x] 从装货时刻反推接驳车出发时刻。
- [x] 在五辆车和两个订单上联合分配资源。
- [x] 验证车辆、月台、载重、燃油、车限和交付期限约束。
- [x] 在候选集合与搜索预算内找最优可行方案，披露搜索受限。

**阶段 4 · 动态重规划**

- [x] 对可信 GPS 和路线进度估算在途 ETA。
- [x] 接收上游延误并触发重规划。
- [x] 接收车辆停用和燃油变化。
- [x] 接收月台可用时间变化。
- [x] 记录重规划前后方案并实现人工锁定。
- [x] 接入 Condense worker 与看板消费者，通过本机 Kafka 端到端验收。

**阶段 5 · 调度界面**

- [x] 保留原有真实底图。
- [x] 在地图叠加候选路线和推荐路线。
- [x] 提供订单查看与本机录入。
- [x] 显示装卸、发车、交付和等待时间轴。
- [x] 显示各策略燃油、等待、成本与准时指标。
- [x] 展示方案差异与变更原因。

**阶段 6 · 道路数据与置信度**

- [x] 按方向、车型与 UTC 时段累计路段样本。
- [x] 显示道路单位里程油耗图层。
- [x] 标注样本覆盖和置信度，样本不足采用基准。
- [x] 用路线不确定时间及缓冲校验交付。

**阶段 7 · 交付证据**

- [x] 对照四种基准策略与联合优化。
- [x] 覆盖八类正常和扰动场景。
- [x] 记录 24 组可复现的仿真结果。
- [ ] 运行托管 Condense 端到端链路并核对输入、输出和消费偏移。待确认独立测试 Topic。
- [x] 在 README 说明实现、运行、复测和部署。
- [ ] 提供本版真实 Pipeline 截图。已附实际代码数据流图，待托管链路运行后取证。
- [x] 附上五分钟以内的浏览器演示视频。
- [x] 公开 GitHub、MIT 许可和可定位到提交的版本标签。
- [ ] 赛事门户正式提交。

</details>

项目采用 [MIT](LICENSE)，随附 Leaflet 保留 [原有许可](public/vendor/leaflet/LICENSE)。开发使用 Codex 辅助实现与审查，验证包括 Python 回归、配对仿真、本机 Kafka 协议测试、Chromium 实际操作及 GitHub 构建。
