# FleetGuard

## v2.1 任務調度

可為車輛建立任務時間窗，以可信圍欄事件記錄到離站，並確認、指派與結案逾時或滯留告警。[操作與部署說明](docs/DISPATCH.md)

## P0 运营看板

使用 Python 3.12 或更新版本，从仓库根目录启动本地演示。

~~~sh
python server.py
~~~

打开 <http://127.0.0.1:3000/> 即可查看合成车队。地图保留 Leaflet 实时定位、车辆筛选和轨迹回放。运营监控提供可信度、告警、围栏、自动行程和停靠、UTC 日统计、可用的燃油估计及可解释风险排名。真实遥测可沿用下方 Condense 链路。

- [版本及各阶段内容](docs/P0-VERSIONS.md)
- [遥测字段审计](docs/TELEMETRY-AUDIT.md)
- [Condense P0 隔离配置](docs/CONDENSE-P0.md)
- [V2.0 验收与参赛材料](docs/P0-SUBMISSION.md)

| GET 路径 | 内容 |
| --- | --- |
| /api/fleet | 原有车辆摘要，位置字段使用最新可信定位，并提供定位时间与质量 |
| /api/vehicles/<车辆编号>/track | 向现有客户端提供相同轨迹数据。加 trusted=1 查询可信定位 |
| /api/intelligence | 质量统计、告警、区域、行程、运营统计与风险 |

## V1.0 已验证的数据链路

FleetGuard 是面向车队管理人员和调度人员的实时车队追踪与运营管理系统，对应 CONFIGURE 2026 的 Fleet Management and Tracking 赛题。

项目采用 Condense 云端流式计算与本地可视化相结合的架构，将持续产生的车辆遥测数据转换为可查询的车辆状态及历史轨迹。

### 系统架构

```text
Condense Data Simulator
        |
        v
Kafka Raw Telemetry
        |
        v
Condense Python Transform
        |
        v
Kafka Normalized Telemetry
        |
        v
Condense Dashboard Backend
        |
        v
HTTPS REST API
        |
        v
Local FleetGuard Dashboard
```

### 已实现功能

- 多车辆实时 GPS 位置追踪。
- 行驶、怠速、停车及数据过期状态识别。
- 车辆搜索、状态筛选与历史轨迹回放。
- Kafka 实时数据校验、标准化与路由。
- 消息消费确认及独立消费者组管理。
- 逐车辆数据时效性监测。
- 云端数据处理与本地可视化解耦。

### 本地启动

要求 Python 3.12 或以上版本。

Windows CMD：

```cmd
set "FLEET_CLOUD_URL=YOUR_CONDENSE_INGRESS_URL"
python cloud_view.py
```

打开 http://127.0.0.1:3000/ 。

本地可视化服务通过 HTTPS 读取 Condense 后端 API，无需直接连接 Kafka，也无需配置 Kafka 密码。

### 实际验证结果

测试日期：2026-11-28。

| 指标 | 测试结果 |
|---|---:|
| 模拟车辆数量 | 5 |
| 单车上报频率 | 约 1 Hz |
| 原始数据输入速率 | 约 5 events/s |
| 实时车辆覆盖率 | 100% |
| 平均观测数据年龄 | 1.73 s |
| 最大观测数据年龄 | 3.46 s |
| 连续更新检查 | 55/55 通过 |
| 测试期间拒绝记录 | 0 |
| Kafka Consumer Lag | 抽样观测为 0 |

以上结果来自当前五辆模拟车辆的短时运行测试，不代表最大系统吞吐量或长期性能保证。

### 当前限制

- 当前使用合成车辆遥测数据。
- Leaflet 道路底图需要访问地图瓦片服务。连接不可用时使用原有 GPS 网格。
- 容器内历史记录尚未配置持久化存储。
- 尚未完成大规模压力测试。
- ETA、路径优化及智能派遣功能仍处于规划阶段。

### 后续开发

1. 多传感器一致性与数据可信度检测。
2. 车队运营效率及异常停靠分析。
3. 地理底图与车辆轨迹优化。
4. 动态 ETA 与运输延误预警。
5. 智能车辆派遣与路线推荐。