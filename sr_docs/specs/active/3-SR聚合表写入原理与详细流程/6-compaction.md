# 6 · Compaction（聚合表）

> 对照：[明细表 6-compaction](../1-SR明细表写入原理与详细流程/6-compaction.md)、
> [主键表 6-compaction](../2-SR主键表写入原理与详细流程/6-compaction.md)。
> **本章是这套文档里证据最硬的一章**——`merged_rows` 直接证明了聚合发生在这里。

---

## 0. 三句话结论

1. **类型是 base / cumulative，和明细表同类**（不是主键表的 update compaction）。
2. **合并时会做聚合**：`merged_rows` 占输入行数的 **90%**，而明细表恒为 **0**。
3. **输出体积只有输入的 1/10 到 1/11**（259KB vs 2.5MB 量级）。

## 1. 实测：两波 base compaction

| 波次 | BE | 时间 | 输出版本 | 输入 rowset | 输入行 | 输出行 | **merged_rows** | 比例 | 输出大小 | 平均耗时 |
|---|---|---|---|---|---|---|---|---|---|---|
| 1 | node-c | 16:44:05 | [0-11] | 11 | 100,000 | 10,000 | **90,000** | **90%** | 259KB | 26.9ms |
| 1 | node-b | 16:44:08 | [0-12] | 12 | 110,000 | 10,000 | **100,000** | **90%** | 261KB | 31.4ms |
| 1 | node-a | 16:44:10 | [0-13] | 13 | 120,000 | 10,000 | **110,000** | **91%** | 256KB | 31.9ms |
| 2 | node-c | 16:44:35 | [0-20] | 10 | 100,000 | 10,000 | **90,000** | **90%** | 263KB | 26.5ms |
| 2 | node-b | 16:44:38 | [0-21] | 10 | 100,000 | 10,000 | **90,000** | **90%** | 259KB | 26.0ms |

> 表中是**一台 BE 上 10 个 tablet 的合计**（每个 tablet 输入约 1 万行、输出约 1 千行）。

## 2. 一行日志读懂"聚合"

```text
compaction finish. status:OK, task info:[CompactionTaskInfo]
  tablet_id:136445, compaction_type:base, output_version:[0-21],
  input_rowsets_num:10, input_rows_num:9760,
  output_num_rows:976, merged_rows:8784, filtered_rows:0,
  output_rowset_size:25971, column_group_size:4, ...
```

| 字段 | 值 | 含义 |
|---|---|---|
| `compaction_type` | **base** | 与明细表同类（不是 PK 的 update） |
| `input_rowsets_num` | 10 | 合并了 10 个 rowset |
| `input_rows_num` | 9,760 | 输入行 |
| `output_num_rows` | **976** | 输出行（≈ key 数） |
| **`merged_rows`** | **8,784** | **被聚合掉的行** = 9,760 − 976 |
| `output_rowset_size` | 25,971 B | 输出体积（输入约 254KB） |
| `column_group_size` | 4 | 垂直合并（VERTICAL_COMPACTION） |

**判断表模型的快捷方式**：

```
merged_rows == 0            → 明细表
merged_rows == 输入 − 输出  → 聚合表
```

## 3. 为什么行数从 9,760 变成 976

因为 20 轮灌的是同一批 key：

```
rowset v2  : 976 行（key A..Z）
rowset v3  : 976 行（key A..Z，同样的 key）
...
rowset v21 : 976 行

合并 + 聚合后：976 行（每个 key 一行，SUM 列累加、REPLACE 列取最后值）
```

这也解释了为什么 `VersionCount` 会从 ~20 掉到 1~7：
一次 base compaction 就能把同 key 的所有版本合成一份。

## 4. 与另两张表 compaction 的对照

| 维度 | 明细表 | 主键表 | **聚合表** |
|---|---|---|---|
| 类型 | base / cumulative | update compaction | **base / cumulative** |
| 触发 | 层内 segment ≥ 5 | 存在"全被覆盖" + 120s 节流 | **同明细表** |
| 节流 | 无 | 每 tablet 120s | **无** |
| 输出行数 | = 输入 | = 输入 − 被覆盖行 | **= 输入 − merged_rows** |
| `merged_rows` | 0 | 0 | **90%** |
| 目的 | 减少 rowset | 回收旧版本 | **减少 rowset + 聚合** |

**关键区别**：聚合表的 compact 不是"搬家"，而是"**重算**"——
同样的 key 要重新跑一遍 SUM/REPLACE。

## 5. 两波 compaction 的时间线

```
16:43:32  r01 开始
   ...   每轮结束 version +1
16:44:05  node-c 第一波 base（合并到 [0-11]）
16:44:08  node-b 第一波 base（[0-12]）
16:44:10  node-a 第一波 base（[0-13]）
16:44:35  node-c 第二波 base（[0-20]）
16:44:38  node-b 第二波 base（[0-21]）
```

- 两波间隔约 **30 秒**，符合"事件驱动 + 检查间隔"的节奏；
- 三台 BE 各自独立调度，合并到的版本不同（[0-11] / [0-12] / [0-13]）；
- **node-a 只看到一波**（日志窗口内），所以它上面的副本 `VersionCount` 更高。

这正好解释了快照里 `VersionCount` 的分布：**1（合并完的）~ 7（没跟上一次的）**。

## 6. 聚合成什么样：体积与行数

| 指标 | 输入 | 输出 | 比例 |
|---|---|---|---|
| 行数 | 100,000 | 10,000 | **1/10** |
| 体积（单 tablet） | ~254KB | ~26KB | **1/10** |

因为同 key 的行被合成一行，ZSTD 又能压一层，所以输出体积也按比例缩小。

## 7. 面试问答

**Q1：聚合表的 compaction 和明细表有什么不同？**
类型相同（base/cumulative），区别是**合并时要重新聚合**：
`merged_rows` 从 0 变成输入行数的 90%，输出行数从"等于输入"变成"等于 key 数"。

**Q2：怎么判断一个表的 compaction 有没有做聚合？**
看 `merged_rows`：为 0 就是纯搬家（明细表），等于 `input - output` 就是聚合。

**Q3：聚合表会不会像主键表那样被 120 秒节流？**
不会。聚合表走 base/cumulative，没有 `update_compaction_per_tablet_min_interval_seconds` 的限制。

**Q4：为什么两波间隔 30 秒？**
事件驱动（导入后触发）加上检查间隔（cumulative 1s / base 60s），
本次第一波在导入中途、第二波在导入结束后。

**Q5：聚合表会不会也有"垃圾行"？**
不会。聚合表没有删除/覆盖语义，物理上的多份是同 key 的重复数据，
聚合后变成一份——不是"垃圾"，而是"待合并"。

## 8. 本章的证据边界

| 结论 | 证据 |
|---|---|
| compaction 时聚合 | ✅ `merged_rows: 8784/9760`（实测） |
| 输出体积缩小 10 倍 | ✅ `output_rowset_size` 对比（实测） |
| 两波间隔 30 秒 | ✅ 日志时间戳（实测） |
| `SUM` 列数值 ×20 | ❌ **没有实测**（缺 `SELECT SUM(amount)`） |
