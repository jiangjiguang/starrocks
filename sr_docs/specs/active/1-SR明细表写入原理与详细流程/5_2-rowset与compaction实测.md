# 5_2 · rowset 与 compaction 实测（阶段 B 结果）

> 数据来源：本次实测的快照与客户端输出（含内网信息，原始日志已移出归档）。
> 表：`demo_db.detail_order_dup_demo`（10 桶 × 3 副本，分区 p20261116）。
> 规模：20 轮 × 10,000 行 = **200,000 行**，轮间 2 秒，全程 Success。

---

## 0. 一句话结论

**每轮导入在每个命中 tablet 上产生 1 个 rowset（版本 +20），但 compaction 会在 rowset 堆到 5 个时把它们合并掉，
所以稳态 rowset 数停在 3~5 —— 而且三台 BE 的进度不同（3 / 4 / 5），因为 compaction 是按副本本地调度的。**

## 1. 基线 vs 结果

| 指标 | data1（导入前） | data2（20 轮后） | 变化 |
|---|---|---|---|
| `demo` 行数 | 1,010 | **201,010** | **+200,000**（20 × 10,000）✔ |
| 每 tablet 的 `Version` | 3 | **23** | **+20** ✔ |
| 每 tablet 的 `VersionCount` | 3 | **3 / 4 / 5** | 没有涨到 23 |
| 单 tablet 行数 | 89 ~ 114 | 19,229 ~ 21,020 | ≈ ×200 |
| 单 tablet 数据量 | 7.1 ~ 11.3 KB | 164.9 ~ 177.5 KB | ≈ **×16** |
| `plain` / `b6` 行数 | 1,010 | 1,010 | 未参与（对照组未跑） |

## 2. 三个假设的判定

### ✅ H1：每次导入在每个命中 tablet 上产生 1 个 rowset

`Version` 从 **3 → 23**，正好 **+20**，与 20 轮完全对应。

```
20 轮导入 → 每轮：publish 时给 10 个命中 tablet 的每个副本推一个新 version
             → 每 tablet 新增 1 个 rowset
             → 20 轮后 version = 3 + 20 = 23
```

这条同时印证了另一件事：**version 是按 tablet 推进的**，不是按表、也不是按分区（否则不会每个 tablet 都是 23）。

### ✅ H2：compaction 会自动介入，把 rowset 压下来

如果 compaction 不管事，20 轮后 `VersionCount` 应该是 **23**（3 + 20）。
实际只有 **3 / 4 / 5**：

| BE | VersionCount（10 个副本全部相同） |
|---|---|
| BE `38124` | **3** |
| BE `10002` | **4** |
| BE `38009` | **5** |

也就是说，20 个新 rowset 里有 **16~17 个已经被合并掉**。

### ❌ H3：rowset 变多会让导入变慢

`client.txt` 里 20 轮的 `load_time_ms`：

```
1229 1201 983 701 635 551 646 577 1620 539
 780 1362 516 525 645 626 606 701 1191 534
```

| 段 | 均值 |
|---|---|
| 前 5 轮 | **950ms** |
| 后 5 轮 | **732ms** |

**没有变慢，后段反而更快。** 原因有两条：

1. 本次 20 个 rowset 量级太小（compaction 完全跟得上）；
2. 单次导入耗时 93% 在读 HTTP body（上一章实测），rowset 数的边际影响被网络噪声淹没。

> 所以 H3 在这个数据量下**不成立**，或者说「还不足以被观察到」。要观察它，得把单 tablet 压到 5~10GB 量级。

## 3. 最有价值的一条：`VersionCount` 的上限 = 配置阈值

BE 侧配置：

```cpp
// be/src/common/config.h:315
CONF_mInt64(min_cumulative_compaction_num_singleton_deltas, "5");
```

**当单 tablet 的 singleton rowset 达到 5 个，cumulative compaction 就触发合并。**
实测三台 BE 的 `VersionCount` 分别是 **3 / 4 / 5** —— 最大值正好卡在 5，与配置完全吻合。

```
rowset 数: 1 → 2 → 3 → 4 → 5 ──触发──→ 合并 → 1~2 → 3 → 4 → 5 ──→ 合并 → ...
                                        ↑
                            稳态就在 3~5 之间震荡
```

**这也解释了为什么你不会看到 `VersionCount` 一路涨到 23**：它不是"堆积到爆"，而是"到阈值就被清"。

## 4. 为什么三台 BE 的 `VersionCount` 不同

同一个 tablet `135216` 的三个副本：

| 副本所在 BE | VersionCount |
|---|---|
| 38124 | 3 |
| 10002 | 4 |
| 38009 | 5 |

**因为 compaction 是按副本、按 BE 本地调度的**，不是全局统一动作：

- 每台 BE 有自己的 compaction 线程池、自己的 score 计算、自己的调度节奏；
- 一台 BE 上的 rowset 何时合并，与另外两台无关；
- 只有 publish / 查询可见性需要按版本对齐，合并过程本身不需要。

> 面试题：*compaction 是集群级的还是副本级的？*
> 答：**副本级、BE 本地**。所以同一 tablet 的三个副本在同一时刻的 rowset 数可以不同（本例 3/4/5），
> 但它们对外提供的 `Version` 必须一致（本例都是 23）。

## 5. 一个反直觉的数据：行数 ×200，数据量只 ×16

| 量 | 倍数 |
|---|---|
| 行数 | ×200 |
| 数据量 | **×16** |
| 压缩后单行 | 约 **8.5 字节**（170KB ÷ 20,101 行） |

两个原因：

1. **20 轮发的是同一份数据**（固定随机种子），重复度极高；
2. **列存 + ZSTD** 对高重复值的压缩率远好于随机数据；compaction 把相同值聚到一起后压缩率还会再升。

**所以本次实测不能用来估"写放大"的字节倍数** —— 想量写放大，得用**每轮不同**的数据（改 `DataUtils02` 的种子/偏移）。

## 6. 顺带验证：分桶是均匀的

10 个 tablet 的单副本行数：**19,229 ~ 21,020**，均值 20,101，**极差/均值 = 8.9%**。

说明 `DISTRIBUTED BY HASH(order_id) BUCKETS 10` 打散得不错。
作为对照：仓库里 `2-demo.sql` 用的是 `HASH(dt, city_id)`，同分区内 `dt` 恒定 → 实际只按 `city_id` 分桶，
低基数 + 默认值 0，会出现严重倾斜（这也是我们在文档里标的反例）。

## 7. 没有纳入本次范围的证据

| # | 证据 | 为什么还需要 |
|---|---|---|
| 1 | BE 日志 `grep -i "cumulative compaction" be.INFO` | `VersionCount` 是瞬时值，日志能给出合并的**次数与时间点** |
| 2 | `information_schema.be_tablets` 的 `NUM_SEGMENT` / `INDEX_DISK` | 前者看小文件，后者量化**索引写放大**（经确认本次不做） |
| 3 | `plain` / `b6` 同规模 20 轮 | 索引与桶数的对照（当前两者仍是 1,010 行） |
| 4 | 每轮不同数据 | 才能真正量出写放大的字节倍数 |

## 8. 面试问答

**Q1：一次导入产生几个 rowset？**
每个被命中的 tablet 各 1 个（不是每表 1 个）。本例命中 10 个 tablet → 10 个 rowset（× 3 副本）。

**Q2：rowset 会无限堆积吗？**
不会。单 tablet 的 singleton rowset 达到 `min_cumulative_compaction_num_singleton_deltas`（默认 5）就触发累计合并，
稳态在 3~5 之间震荡（本次实测三台 BE 分别是 3/4/5）。

**Q3：三个副本的 rowset 数会一样吗？**
**不一定**。compaction 是副本级、BE 本地调度的，本例同一 tablet 的三个副本分别是 3/4/5；
但对外可见的 `Version` 必须一致（本例都是 23）。

**Q4：怎么观察 compaction？**
本地表不能用 `SHOW PROC '/compactions'`（那只覆盖存算分离表），要看：
`SHOW TABLETS` 的 `VersionCount` 变化、BE 的 `/metrics` 里 `tablet_cumulative_max_compaction_score`、
BE 日志里的 `cumulative compaction`。

**Q5：重复导入同一份数据，数据量会线性涨吗？**
不会线性。本例行数 ×200、数据量只 ×16（重复值 + 列存压缩）。要量真实写放大必须换数据。
