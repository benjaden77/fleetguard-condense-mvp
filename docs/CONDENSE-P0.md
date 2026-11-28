# Condense 隔离验证

部署 P0 流处理时使用新的 Condense 应用实例、新的 Kafka 消费组及单独的目标 Topic。输入可以是获授权的测试源，或通过独立消费组读取已获授权的现有输入。输出 Topic 必须已创建且彼此不同。从 GitHub 的对应版本标签检出源代码，构建文件位于 condense/Dockerfile。

| 环境变量 | 用途 |
| --- | --- |
| FLEET_INTELLIGENCE_ENABLED | 设为 1 启用状态计算和遥测富化 |
| KAFKA_INPUT_TOPIC | 原始遥测输入 |
| KAFKA_OUTPUT_TOPIC | 兼容原有格式的归一化遥测输出 |
| KAFKA_EVENT_TOPIC | 告警、围栏、路线及行程事件。接收离线定时事件时需要配置 |
| KAFKA_QUALITY_TOPIC | 可选，每条有效输入的数据质量结果 |
| KAFKA_REJECTED_TOPIC | 可选，无法归一化的消息来源位置。原始值保留在输入流 |
| FLEET_INTELLIGENCE_CONFIG_JSON | 可选，规则、区域与路线配置。Worker 和看板使用相同值 |
| FLEET_INTELLIGENCE_CLOCK | 默认为 wall。历史回放可设为 event，暂停系统时钟触发的离线计时 |
| KAFKA_GROUP_ID | P0 专用消费组 |
| KAFKA_OFFSET_RESET | latest 或 earliest。只在该消费组没有已提交位置时使用 |

Kafka 连接、TLS 和凭据沿用既有变量名，由工作区密钥配置。配置示例中使用演示地点：

~~~json
{
  "state": {"overspeed_kmh": 90, "offline_seconds": 30},
  "quality": {"max_accuracy_m": 50},
  "zones": [
    {"id": "depot", "name": "Demo Depot", "category": "stop", "latitude": 11.89, "longitude": 75.75, "radiusM": 150},
    {"id": "yard", "name": "Demo Yard", "category": "restricted", "points": [[11.89, 75.76], [11.90, 75.76], [11.90, 75.77]]}
  ],
  "routes": [
    {"id": "r1", "name": "Demo Route", "corridorM": 140, "points": [[11.89, 75.75], [11.90, 75.76]]}
  ]
}
~~~

从仓库根目录可执行：

~~~sh
docker build -f condense/Dockerfile -t fleetguard-transform:p0 .
docker build -f cloud/Dockerfile -t fleetguard-dashboard:p0 .
~~~

转换器逐车保留内存状态，先等待配置的所有 Kafka 输出确认，再同步提交输入偏移。部署时使用单实例，并确认同车输入由同一分区有序交付。消息重试可能重新投递已成功写出的记录，事件下游可按 id 去重。进程重启后需要通过保留的遥测按顺序回放来重建规则上下文。关闭或重启前应保留输入记录和部署范围内的历史存储。

验证时检查归一化输出字段、事件 Topic 中的开始和恢复，以及质量 Topic 中的重复和乱序结果。当前隔离版本包含本地 Kafka 路由和确认顺序测试，远端 broker、Topic ACL 及 Condense 应用仍需在隔离环境实测。
