# 3_2 · 写入流程 FAQ（聚合表）

> 全部基于本次实测（原始日志含内网信息，已移出归档）+ SR 3.3.6 源码；无法实测的地方会明确标注。

---

## Q1：灌了 20 轮 × 1 万行，为什么 `COUNT(*)` 还是 10,000？

因为 **key 相同**：20 轮发的是同一份数据（固定种子），`(dt, order_id, city_id)` 完全重复。

| 表 | 20 轮后 `COUNT(*)` | 原因 |
|---|---|---|
| 明细表 | 201,010 | 无唯一性，全保留 |
| 主键表 | 10,000 | 覆盖 |
| **聚合表** | **10,000** | **按 key 聚合（批内聚合 + 查询时 merge-on-read）** |

## Q2：那物理上到底有多少行？

**约 20,000 行/tablet**（20 个 rowset × 约 1,000 行），因为跨批次不合并。

实测证据（compaction 输入）：

```text
input_rowsets_num:10, input_rows_num:9760 → output_num_rows:976, merged_rows:8784
```

10 个 rowset 共 9,760 行，合并后只剩 976 行 ≈ key 数。

> 所以聚合表也是"**物理多份、逻辑一份**"，和主键表有点像，但机制完全不同：
> 主键表靠 delvec 标记旧版本，聚合表靠查询时求和。

## Q3：为什么 `merged_rows` 是 8,784，而明细表是 0？

| | 明细表 | 聚合表 |
|---|---|---|
| compaction 做什么 | 把行搬过去 + 压缩 | 把行搬过去 + **按 key 合并** |
| `merged_rows` | **0** | **8,784** |
| `output_num_rows` | = 输入 | = 输入 − merged |

`merged_rows` 是判断"会不会聚合"的最直接指标。

## Q4：为什么 `SHOW TABLETS` 里 `DataSize` 显示 0B？

**FE 的副本信息还没刷新**，不是没有数据。

- `SHOW TABLETS` 的 `DataSize`/`RowCount` 来自 BE 心跳上报的副本信息；
- 本次快照是在导入刚结束时采的（16:45），BE 还没来得及上报；
- 数据确实存在——compaction 日志里 `output_rowset_size: 25,971` 就是证据。

> 经验：采 `SHOW TABLETS` 要等 **1~2 分钟**（等一次心跳），否则体积字段不可信。

## Q5：`SUM` 列真的会翻倍吗？

**会**，但本次**没有实测值**（资料缺口）。

机制上：`SUM` 的语义就是"跨批次累加"——

- 每一轮的 `amount` 都写进一个新的 rowset；
- 查询时 `merge-on-read` 把 20 个 rowset 的同 key 行相加；
- 所以 `SUM(amount)` ≈ 单轮值的 20 倍。

一条 SQL 就能验证：

```sql
SELECT SUM(amount) FROM demo_db.detail_order_agg_demo;
-- 与单轮的 SUM(amount) 对比，应约为 20 倍
```

## Q6：`REPLACE` 和 `REPLACE_IF_NOT_NULL` 有什么区别？

| 函数 | 行为 | 坑 |
|---|---|---|
| `REPLACE` | 后写的值直接覆盖 | **如果新值是 NULL，会把旧值覆盖成 NULL** |
| `REPLACE_IF_NOT_NULL` | 新值非 NULL 才覆盖 | 适合"部分字段更新" |

我们这张表用的是 `REPLACE`，本次数据里 `pay_time` 可能为 NULL——
如果后续出现"本来有值、后来传 NULL"，`REPLACE` 会把它清掉，这是实际生产里最常见的坑。

## Q7：为什么聚合表建不了 BITMAP / Bloom / NGRAMBF？

**这三种索引在 AGG 表上都只能建在 key 列。**

| 索引 | 校验代码 | 规则 |
|---|---|---|
| BITMAP | `IndexDef.checkColumn` | AGG/UNIQUE 只能 key 列 |
| Bloom | `PropertyAnalyzer:756` | AGG/UNIQUE 只能 key 列 |
| NGRAMBF | `BloomFilterIndexUtil:97` | AGG/UNIQUE 只能 key 列 |

源码注释还写明了 bloom 的原因：

```text
// Although the implementation supports bloom filter for replace non-key column,
// for simplicity and unity, we don't expose that to user.
```

我们的 key 是 `dt, order_id, city_id`，在这三列上建索引没意义，
所以这张表**一个二级索引都没有**。

## Q8：聚合表写入比明细表快还是慢？

本次实测（同数据量、同 20 轮）：

| 表 | `load_time_ms` 均值 |
|---|---|
| 明细表 | ~800 |
| 主键表 | ~650 |
| **聚合表** | **~738** |

**没有显著差异**——瓶颈都是读 HTTP body，写入侧只占一小部分。
聚合表少了索引构建（0 个二级索引），理论上略轻，但差异被 body 读取掩盖了。

## Q9：查询时聚合会不会很慢？

取决于两个因素：

| 因素 | 影响 |
|---|---|
| 同 key 的 rowset 数 | 越多，扫描行数越多（读放大） |
| compaction 是否及时 | 合并后同 key 只剩 1 份，查询就快 |

本次 20 轮结束后有两波 base compaction，把 rowset 数压到 1~7，
所以读放大不会持续累积。

## Q10：三张表怎么选？

| 场景 | 推荐 |
|---|---|
| 明细流水、只追加 | 明细表 |
| 需要按主键更新/删除 | 主键表 |
| **预聚合的指标表（PV/UV/金额汇总）** | **聚合表** |
| 需要 bitmap/bloom 加速过滤 | 明细表或主键表（聚合表受限） |
| 需要频繁点查单行 | 主键表（主键索引 O(1)） |
