# 3_2 · 写入流程 FAQ（主键表）

> 全部基于本次实测（原始日志含内网信息，已移出归档）。对照文档：[明细表 3_2 篇](../1-SR明细表写入原理与详细流程/3_2-写入流程FAQ.md)。

---

## Q1：为什么灌了 20 轮 × 1 万行，行数还是 10,000？

因为 20 轮发的是**同一份数据**（固定随机种子，key 完全相同），主键表每次都是 **upsert 覆盖**。

| | 明细表 | 主键表 |
|---|---|---|
| 20 轮后行数 | 1,010 → **201,010** | 0 → **10,000** |
| 原因 | 无唯一约束，全保留 | key 唯一，后写覆盖 |

> 这不是 bug，正是明细表与主键表最本质的差别。想验证"真的覆盖了"，看
> `apply_rowset_commit` 里的 `#op(upsert:1046 del:0)`——每轮都在 upsert 同一批 key。

## Q2：为什么 VersionCount 是 18~20，而明细表只有 3~5？

因为 **update compaction 被节流**：

```cpp
// be/src/common/config.h:332
CONF_mInt32(update_compaction_per_tablet_min_interval_seconds, "120");   // 每 tablet 2 分钟
```

实测同一个 tablet 两次 compaction：

```
10:48:34  pick:1/valid:2      ← 导入刚开始
10:50:44  pick:19/valid:20    ← 导入结束 76 秒后（间隔 2 分 10 秒）
```

20 轮在 40 秒内跑完，只来得及压 1 次，所以剩下 19 个 rowset。
明细表的 base/cumulative 没有这个节流（到 5 个就压），所以能收敛到 3~5。

## Q3：为什么主键表磁盘是明细表的 3.5 倍？

| | 明细表 | 主键表 |
|---|---|---|
| 每 tablet 数据量 | 165~178 KB | **577~683 KB** |
| 单行成本 | ~8.5 B | ~30 B |
| 快照时 rowset 数 | 3~5 | **18~20** |

**不是存储格式差异，是 compaction 进度差异**：

- 明细表合并后，同一 key 的 20 份副本**相邻存放**，ZSTD 压缩率极高；
- 主键表还有 18 个 rowset 没合并，每份独立压缩，重复内容跨 rowset 无法共享。

导入结束 2 分钟后那次 `pick:19/valid:20` 会一次性清掉，磁盘随之回落。

## Q4：`#delfile:0` 但 `total del/row 94%`，矛盾吗？

不矛盾，它们说的是两件事：

| 字段 | 含义 | 本次 |
|---|---|---|
| `#delfile` | **显式删除文件**（`__op=0` 的 DELETE 批次） | 0（我们没有发删除） |
| `total del/row` | 通过 **apply 打删除标记**被覆盖的旧版本行 | 18,828/19,874 = **94%** |

前者是"用户要求的删除"，后者是"覆盖产生的失效行"。

## Q5：apply 在 publish 之后，会不会短时间读到脏数据？

理论上存在这个窗口：版本已可见（publish 完成），但主键索引还没更新（apply 未完成）。
SR 的做法是 `TabletUpdates` 在 publish 与 apply 之间加锁，**查询侧要等 apply 完成后才按新版本读**；
日志里 `#pending` 字段就是标记"这个 rowset 还在等 apply"。

## Q6：主键索引占多少内存？怎么估？

粗略公式：

```
内存 ≈ key 数量 × (key 编码长度 + 索引项开销)
```

本次单 tablet 约 2 万行，索引开销可以忽略。
生产上如果单 tablet 千万级行，主键索引会成为主要内存项——这也是 `persistent_index=true` 存在的原因
（把索引放磁盘、内存只留 L0 缓冲）。

## Q7：persistent index 什么时候落盘？

按内存阈值：

```properties
l0_min_mem_usage=2097152      # 2MB 起步
l0_max_mem_usage=104857600    # 100MB 上限，超过就 flush 到 L1
l0_max_file_size=209715200    # 单个 L1 文件 200MB
max_allow_pindex_l2_num=5     # L2 最多 5 个文件
```

本次数据量太小（单 tablet 2 万行），**没有触发落盘**，日志里看不到 `persistent_index.cpp` 的记录。

## Q8：旧版本什么时候真正消失？

三步走：

```
① 被新版本覆盖        → apply 打删除标记（delvec），物理数据还在
② update compaction   → 把"全部被覆盖"的 rowset 合并成 0 行 rowset
③ 垃圾回收            → 0 行 rowset 被移除，磁盘释放
```

本次第 ② 步在导入结束后 76 秒发生（10:50:44，pick 19/20）。

## Q9：为什么明细表的 20 轮里没有 update compaction？

`update_compaction` 只服务主键表（合并同 key 多版本 + 维护主键索引）。
明细表没有唯一性，走的是 base/cumulative，日志里会出现 `compaction_type:base` 这类记录。

## Q10：哪些行为是主键表独有的？

| 行为 | 明细表 | 主键表 |
|---|---|---|
| `__op` 列 | ❌ | ✅ |
| upsert/delete 拆分 | ❌ | ✅ |
| 主键索引维护 | ❌ | ✅（每次 apply） |
| delvec | ❌ | ✅ |
| update compaction | ❌ | ✅ |
| 行数因覆盖而不涨 | ❌ | ✅ |

## Q11：如果要做真正的删除，怎么发？

需要两件事：① 建表时带 `__op` 列；② 数据里 `__op = 0`。

```sql
-- 建表时显式声明（本 demo 没有）
`__op` tinyint NOT NULL DEFAULT "1" COMMENT "0=delete, 1=upsert"
```

Stream Load 时把 `__op` 放进 columns 头即可。本次没做，所以 `#delfile:0`。

## Q12：主键表和明细表的导入性能差多少？

本次同数据量（20 轮 × 1 万行）：

| | 明细表 | 主键表 |
|---|---|---|
| `load_time_ms` 均值 | ~800 | ~650 |
| FE `write cost` | 381ms（1000 行那次） | 696ms（1 万行） |
| 趋势 | 无变慢 | 无变慢 |

**性能上没有显著差异**——两者的耗时都由"读 HTTP body"主导（见 [4-写入执行计划](4-写入执行计划.md)）。
主键表多出的 apply 只有 1ms/次，不是瓶颈。
