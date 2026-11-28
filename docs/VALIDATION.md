# FleetGuard — System Validation

## E01 — Telemetry Sampling

从 Kafka 原始数据通道抽取连续五个采样周期的数据。

- 样本数量：25 条。
- 独立车辆：5 辆。
- 单车上报频率：约 1 Hz。
- 车队输入速率：约 5 events/s。
- 观测期间未出现采样周期缺失。
- 静止车辆仍然持续发送遥测数据。

## E02 — Kafka Consumer Lag

检查 Transform 和 Dashboard 两个正式消费者组。

两个消费者组在观测时均处于 Stable 状态，两个分区的消费积压均为 0。

该结果仅代表观测时刻，并不意味着系统在所有时间均无积压。

## E03 — Partition Coverage and Recovery

### Problem

系统整体持续接收数据，Kafka Consumer Lag 为 0，但只有两辆车保持实时更新，另外三辆车的数据已经过期超过 21 分钟。

运行日志显示 Dashboard 实例仅获得一个 Kafka 分区：

```text
KAFKA_ASSIGNED | partitions=1
```

### Resolution

为 Dashboard 配置独立消费者组，重新建立消费连接，避免与其他消费者共享分区。

### Results

| Metric | Before | After |
|---|---:|---:|
| Fresh vehicle coverage | 40% | 100% |
| Fresh vehicles | 2/5 | 5/5 |
| Stale vehicles | 3 | 0 |
| Maximum observed data age | 1346.24 s | 3.46 s |

修复后进行了连续 12 轮监测：

- 60 个车辆时效性观测值。
- 55/55 次跨轮次车辆更新时间检查通过。
- 累计接收数量由 120 增至 470。
- 平均观测数据年龄约 1.73 秒。
- 数据拒绝数量为 0。

更换消费者组后恢复了完整车辆覆盖，但原消费者组中其他成员的身份尚未确定。

## Engineering Conclusions

Kafka Consumer Lag alone is insufficient to guarantee application-level data completeness.

除了消费者组积压，还需要监测分区覆盖率、逐车辆数据时效性和端到端数据完整性。

当前数据年龄定义为后端查询时间减去车辆遥测采样时间，并不等同于纯系统处理延迟。