# FleetGuard v3.2

[English](README.md) · **简体中文** · [繁體中文](README.zh-TW.md)

[个人网站项目介绍（繁体中文）](https://tods-notes.netlify.app/projects/fleetguard/) · [项目 PDF](docs/submission/project-description.pdf) · [验收 PDF](docs/submission/validation-results.pdf) · [提交清单](docs/submission/REVIEW-CHECKLIST.md)

## 项目概览

FleetGuard 是为 CONFIGURE 2026 黑客松 **Fleet Management and Tracking（车队管理与追踪）** 赛题开发的调度系统。它将车辆定位与燃油遥测、联合规划和订单执行放在同一工作台，协助调度员安排多段运输。v3.2 参赛场景包含 **5 辆模拟卡车、8 个站点和 2 个订单**。 [项目简介](docs/submission/PROJECT.md)

## 要解决的问题

当车辆油量不足、道路阻断或月台无法使用时，首程变化可能继续影响接驳和交付。调度员需要快速确认受影响的订单、剩余时间，以及仍能完成交付的车辆、路线和月台。

## 解决方案

系统校验遥测，将可信 GPS、燃油读数与订单和资源事件结合。Worker 重算剩余运输计划。Simulator 确认可执行的版本，并回报出发、转运和交付等里程碑。看板并列展示计划和实际仿真时间。

## 无需 Kafka 的本地演示

在仓库根目录使用 Python 3.12 或更新版本。此模式可直接运行，无需 Kafka Broker、Docker 或第三方 API 密钥。

**Linux 和 macOS**

```sh
FLEET_MODE=demo FLEET_SIMULATION=1 python3 server.py
```

**Windows PowerShell**

```powershell
$env:FLEET_MODE = 'demo'
$env:FLEET_SIMULATION = '1'
python server.py
```

打开 Simulation 工作区。保持仿真暂停，在 **Scenario controls → Change vehicle fuel** 中将 `TRUCK_003` 设为 **2%**。查看 `ORDER_001`，末程车辆会改派为 `TRUCK_004`，计划从修订 1 更新到修订 2。选择 **Advance 5 min** 或 **Resume** 查看执行过程。 [打开本地 Simulation](http://127.0.0.1:3000/#simulation)

## 六个工作区

| 工作区 | 查看内容 |
| --- | --- |
| **Simulation** | 按订单查看已观测轨迹、剩余路线、候选路线和空车调位，比较计划和实际里程碑，也可注入异常。 |
| **Optimization** | 比较策略及修订，查看车辆、货物和月台计划，以及油耗与交付时间的权衡。 |
| **Fleet overview** | 选车或跟随车辆，查看最新定位、车速、油量、航向及已上报传感器值。 |
| **Dispatch** | 建立地理围栏任务，记录告警确认、指派和结案。 |
| **Operations** | 查看 GPS 质量、风险构成、告警、利用率、行程及标注来源的遥测趋势。 |
| **Replay** | 拖动历史轨迹时间轴，查看同步的车速、燃油、状态和事件标记。 |

## 系统架构

![FleetGuard 的 Simulator、Worker 和 Dashboard 通过四条 Kafka Topic 连接](docs/submission/architecture.png)

| 服务 | 职责 |
| --- | --- |
| **Simulator** | 执行本轮仿真的计划，发送原始遥测，反馈计划确认和执行里程碑。 |
| **Worker** | 归一化遥测并检查数据质量，按运营变化重算计划。 |
| **Dashboard** | 读取归一化遥测和规划快照，提供六个工作区。 |

## Condense 集成

| Kafka Topic | 运行配置 |
| --- | --- |
| 原始遥测 | Simulator 的 `KAFKA_SIMULATION_TELEMETRY_TOPIC` → Worker 的 `KAFKA_INPUT_TOPIC` |
| 归一化遥测 | Worker 的 `KAFKA_OUTPUT_TOPIC` → Dashboard 的 `KAFKA_INPUT_TOPIC` |
| 业务及执行事件 | `KAFKA_OPTIMIZATION_EVENT_TOPIC` 承载操作事件、执行里程碑及计划确认。 |
| 规划结果 | Worker 写入 `KAFKA_OPTIMIZATION_RESULT_TOPIC`，Simulator 和 Dashboard 订阅。 |

托管沙盒已观察到三个服务启动及原始遥测发布，完整托管闭环仍待验证。本地回环测试已通过 Kafka 协议串联 Simulator、Worker 和 Dashboard。

## 联合优化

优化器比较固定用车、动态用车及路线和资源联合策略，并考虑载重、燃油储备、道路可用性、交付窗口和月台占用。重算时保留已完成的里程碑和受保护的安排。输出包括配车、月台、估计油耗、到达时间与不可行约束。

## 部署与配置

在同一个源码版本中，从 `condense/simulator/Dockerfile`、`condense/Dockerfile` 和 `cloud/Dockerfile` 构建三个服务。使用相同的 `FLEET_SIMULATION_RUN_ID`、四条已授权 Topic、独立消费组及可写状态路径。Worker 设置为 `FLEET_OPTIMIZATION_MODE=simulation`。托管看板用 `FLEET_OPTIMIZATION_TOKEN` 控制访问。有操作权限且需提交业务事件时才启用 `FLEET_SIMULATION_WRITE=1`。 [环境变量、分阶段部署及回滚](docs/V3.2-EXECUTION.zh-CN.md)

## 验证与基准

![FleetGuard v3.2 本地验证与基准结果](docs/submission/validation.png)

| 检查项 | 本地结果 |
| --- | --- |
| 回归测试 | **115 项通过**。 |
| 统一仿真 | 两个订单均完成交付。2% 油量事件触发换车，关闭所选道路后触发改道。 |
| Kafka 回环 | 看板显示五辆车、出发里程碑、2% 油量更新及修订 1、2 的确认。 |
| 种子基准 | **16/24** 组可行，**35/51** 次交付准时，两项与对照结果一致。一次本地配对测量的 p95 规划耗时从 **641 ms** 变为 **771 ms**。 |

```sh
python3 -m pip install -r condense/requirements.txt
python3 -m unittest discover -s tests -v
python3 -m scripts.verify_simulation_stream
python3 -m scripts.benchmark --json
```

[五组复现实验及证据范围](docs/V3.2-EXECUTION.md#verify-and-reproduce) · [48 项验收台账](docs/V3.2-EXECUTION.zh-CN.md#48-项验收台账)

## 已知限制

- 内置车队、道路几何和传感器读数来自仿真，地图底图用于地理定位。真实 OpenRouteService 重卡路线需要配置车型及密钥，并单独验证。
- 基准覆盖 24 组种子场景，耗时反映本地运行环境和这组场景。
- 托管 Condense 的完整执行闭环仍待验证。已验证的行为可用本地演示和 Kafka 回环测试复现。

## 许可

本项目采用 MIT 许可。 [许可证](LICENSE) · [第三方组件与来源](docs/submission/THIRD-PARTY.md)
