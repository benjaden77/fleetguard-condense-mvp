# FleetGuard P0 分阶段版本

每个版本标签指向同一开发分支上的一个提交，后续标签包含此前的阶段。V1.0 是原有 Leaflet 地图基线。

| 版本 | 内容 |
| --- | --- |
| V1.0 | 保存在 GitHub 上验证过的 Leaflet 地图版本 |
| V1.1 | 遥测字段审计和兼容归一化 |
| V1.2 | 流式 GPS 数据质量、去重、乱序处理和可信位置 |

在 V1.2 转换器中设置 FLEET_INTELLIGENCE_ENABLED=1，将数据质量和上一条可信位置写入原有输出遥测的 intelligence.quality 字段。源数据保留在原有 Kafka 输入流。基础输出字段及车辆分区键继续使用既有格式。V1.2 可在独立 Condense 应用中与 V1.0 并行验证。
