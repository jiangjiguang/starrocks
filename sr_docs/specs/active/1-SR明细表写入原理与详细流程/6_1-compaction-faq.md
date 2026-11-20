# 6_1 · Compaction FAQ：score 指标、size-tiered 与"score 一直很大"

> 依据：SR 3.3.6 源码（`size_tiered_compaction_policy.cpp`、`tablet_manager.cpp`、`tablet.cpp`）
> + 本次 compaction 实测日志（含内网信息，原始日志已移出归档）。

---

# 1. 三个 score 指标是什么？score 怎么算？什么时候才真的发起？

## 1.1 先纠正一个非常容易误解的点

这三个 gauge 的名字里有 `max`，但**它不是"历史峰值"，而是"当前这一刻扫描到的最高分 tablet 的分数"**。

源码里作者自己留了注释（`tablet_manager.cpp:734`）：

```cpp
// TODO(lingbin): Remove 'max' from metric name, it would be misunderstood as the
// biggest in history(like peak), but it is really just the value at current moment.
```

而且它**只在选出 `best_tablet` 时才 `set_value`**：

```cpp
if (best_tablet != nullptr) {
    ... tablet_base_max_compaction_score.set_value(highest_score);      // base
    ... tablet_cumulative_max_compaction_score.set_value(highest_score); // cumulative
}
```

推论（很重要）：**没有候选时指标不会归零，会保留上一轮的值**。
所以判断"score 一直很大"时，不能只看这一个数字，要结合 `wait_*_task_num` 和日志里最近一次 `pick tablet ... score=`。

## 1.2 三者的区别

| 指标 | 覆盖的表 | 含义 |
|---|---|---|
| `tablet_base_max_compaction_score` | 所有本地表 | base compaction 的当前最高分 |
| `tablet_cumulative_max_compaction_score` | 所有本地表 | cumulative compaction 的当前最高分 |
| `tablet_update_max_compaction_score` | **仅主键表** | update compaction（delete vector / row store 合并）的当前最高分 |

明细表（DUP）**永远不会让 update 那个指标动**——它只对主键表有意义。

对应日志（VLOG 级别，开了才能看到）：

```
Found the best tablet to compact. compaction_type=base tablet_id=135216 highest_score=49
```

## 1.3 score 有两套算法，别混

| 层 | 函数 | 干什么 | 特点 |
|---|---|---|---|
| **指标层** | `Tablet::calc_base_compaction_score()` / `calc_cumulative_compaction_score()` | 给 metric、挑"最该压"的 tablet | 轻量估算（遍历 rowset 元数据） |
| **调度层** | `SizeTieredCompactionPolicy::_cal_compaction_score()` | 决定**具体合并哪几个 rowset**、分值多少 | 完整公式，参与最终抉择 |

也就是说：**指标上的 score ≠ 日志 `pick tablet ... score=` 的值**，两者来源不同。看趋势用指标，看细节用日志。

## 1.4 调度层 score 的完整公式

```cpp
// size_tiered_compaction_policy.cpp:87
double score = segment_num;                       // ① 该层所有 rowset 的 compaction_score 之和

if (keys_type == DUP_KEYS) {
    score += ((double)(total_size - level_size) / level_size) * 2;      // ② DUP：只看写放大，系数 2
} else {
    score += (segment_num - 1) * 2 + ((double)(total_size - level_size) / level_size);  // 聚合/主键还看读放大
}

score = std::min((double)config::size_tiered_level_multiple * 3 + segment_num, score);   // ③ 归一化上限

int64_t level_bonus = 0;                                     // ④ 层级加成：层越小越优先（上限约 8）
for (int64_t v = level_size; v < _max_level_size && level_bonus <= 7; ++level_bonus) {
    v = v * _level_multiple;
}
score += level_bonus;

if (reached_max_version) score *= 2;                          // ⑤ 候选 rowset 数超 90%*tablet_max_versions 时加倍
```

四个变量怎么来的：

| 变量 | 含义 | 来源 |
|---|---|---|
| `segment_num` | 该层内 rowset 的 `compaction_score` 累加（落盘 rowset 约等于 segment 数） | `segment_num += rowset->rowset_meta()->get_compaction_score()` |
| `level_size` | 该层**第一个 rowset** 的磁盘大小（0 字节的 rowset 记作 1） | `rowset_size = data_disk_size() > 0 ? ... : 1` |
| `total_size` | 该层所有 rowset 大小之和 | — |
| `level_bonus` | 由 `level_size` 与 `_level_multiple` 推出来的层号 | 上面的循环 |

**用实测验证**：第一波 `segment_num=11, level_size=1, total_size=337606, score=49`
→ 数据加成 (337606-1)/1×2 极大 → 被上限截断为 `level_multiple×3 + 11`，再加 level_bonus，
得到 49（说明该集群 `size_tiered_level_multiple` 实际配置为 10 量级）。**第二波 score=27.222 是带小数的**，
因为该层首 rowset 不是 1 字节的空 rowset，数据加成没被完全截断。

## 1.5 达到什么条件才真正提交任务

按代码顺序，全部满足才提交：

| # | 条件 | 出处 |
|---|---|---|
| 1 | tablet 状态是 `TABLET_RUNNING` | `need_compaction` |
| 2 | 候选 rowset **> 1 个** | `candidate_rowsets.size() <= 1` → NotFound |
| 3 | 分出的某一层 `segment_num >= min_compaction_segment_num` | 见下 |
| 4 | 该层是所有层里 score 最高的 | `priority_levels.begin()` |
| 5 | 该层版本连续（无缺失） | `_check_version_continuity` |

`min_compaction_segment_num` 的算法：

```cpp
min_compaction_segment_num = std::max(2L,
    std::min(config::min_cumulative_compaction_num_singleton_deltas,  // 5
             _level_multiple));                                       // DUP = 10
// → max(2, min(5,10)) = 5
```

**所以对 DUP 表：一层的 `segment_num` 达到 5 就会提交**（这与我们实测的 `VersionCount` 稳态 3~5 完全吻合）。

再往下，`base` 还是 `cumulative` 取决于**选中层的首行是不是 version 0**：

```cpp
if (_rowsets[0]->start_version() == 0) _compaction_type = BASE_COMPACTION;
else                                   _compaction_type = CUMULATIVE_COMPACTION;
```

### 额外会强制走 base 的几种情况

| 触发 | 配置/条件 |
|---|---|
| 距上次 base 超过 24 小时 | `base_compaction_interval_seconds_since_last_operation=86400` |
| delete 谓词过多 | `delete_predicates().size() >= tablet_max_versions/10`（=100） |
| 候选里含 delete version | 上面代码里的 delete version 分支 |
| 手动触发 | `ALTER TABLE t BASE COMPACT` |

### 一个容易被忽略的"跳过"规则

DUP 表如果**最大那个 rowset 已经很大**（> `max_segment_file_size × 0.8`）且 segment 不重叠，
在没有强制 base 时会**跳过它**，避免每次导入都把大文件重写一遍：

```cpp
if (keys_type == DUP_KEYS && skip_dup_large_base_rowset && !force_base_compaction &&
    !rowset->rowset_meta()->is_segments_overlapping() &&
    rowset->data_disk_size() > config::max_segment_file_size * 0.8) { continue; }
```

---

# 2. size-tiered 详细说明

## 2.1 要解决的问题

不做分层的话：一个大 rowset（300MB）+ 九个小 rowset（各 10KB）一起去合并，
结果是**每次都要重写那 300MB**，写放大爆炸。
size-tiered 的思路：**只合并"体量相近"的 rowset**，让大小成层级分布，避免反复重写大文件。

## 2.2 参数

| 配置 | 默认 | 含义 |
|---|---|---|
| `enable_size_tiered_compaction_strategy` | true | 总开关 |
| `size_tiered_level_num` | 7 | 层数 |
| `size_tiered_level_multiple` | 5 | 层间倍数（非 DUP） |
| **`size_tiered_level_multiple_dupkey`** | **10** | **DUP 表用这个（更激进的合并）** |
| `size_tiered_min_level_size` | 131072（128KB） | 最小层基准 |
| `_max_level_size` | `128KB × multiple^7` | 最大层（实际兜底，极大） |

生效的倍数：`_level_multiple = max(dupkey=10, 5) = 10`（DUP 表）。

## 2.3 分层算法（伪代码，对应源码 143~320 行）

```text
rowsets = 该 tablet 所有候选 rowset，按版本升序

for rowset in rowsets:
    if rowset.is_compacting():        # 正在被别的任务合并
        结束当前层；跳过它；继续
    if rowset.start_version != 上一个 end_version + 1:   # 版本断档（中间版本已合并/缺失）
        结束当前层；重开一层
    if 当前层为空:
        level_size = rowset.size（0 则记 1）
    # 断层条件：新 rowset 比本层基准小一个数量级以上
    if level_size > size_tiered_min_level_size
       and rowset.size < level_size
       and level_size / rowset.size > (level_multiple - 1):     # DUP: > 9
        结束当前层；用这个 rowset 重开一层
    # delete version 会强制把上层一起吞并（否则删除无法生效）
    ...
    当前层.append(rowset)；segment_num += rowset.compaction_score
    如果本层首行是 version 0 → 这层最终会被判为 BASE

每层算 score → 放进优先队列（score 高者优先、同分取版本更靠后的）
最终只选 1 层：score 最高、且 segment_num >= 5
```

## 2.4 为什么这样能降写放大

| 场景 | 不分层 | size-tiered |
|---|---|---|
| 1 个 300MB + 9 个 10KB | 每次合并重写 300MB | 只把 9 个小 rowset 合成 1 个（约 90KB），300MB 那个跳过 |
| 合并后分布 | 一直是一个巨无霸 + 一堆碎片 | 形成 10KB / 100KB / 1MB / 10MB 的层级 |

## 2.5 对我们这次实测的解释

11 个 rowset 全是"同一量级的小 rowset"（每个约 30KB），所以被归成**同一层**，
score 被数据加成顶到上限，策略选择「把这一层全部合并成一个」——这就是日志里
`output_version:[0-11]`、`input rowsets size:11` 的由来。
同时因为首行是 version 0，类型判为 **base**。**不是"因为旧所以 base"，而是"因为层里包含 version 0"。**

---

# 3. score 一直很大，怎么处理

## 3.1 先分诊，别急着调参数

| 现象 | 先查什么 | 说明 |
|---|---|---|
| score 高但 `wait_*_task_num` = 0、`running` = 0 | 可能只是**指标粘住了旧值** | 该指标没任务时不归零，看日志 `pick tablet ... score=` 确认 |
| score 高 + `wait` 队列持续 > 0 | compaction **产能不足** | 见 3.3 |
| score 高 + `wait` = 0 且 `VersionCount` 仍在涨 | 检查筛选条件 | 可能版本断档 / 大 rowset 被跳过 / 有 delete version |
| 单 tablet 数据量只有几 MB | **桶太多或分区太小** | 这是设计问题，调参数只能治标 |

## 3.2 三种根因，三种解法

### ① 产生速度 > 消化速度（最常见）

| 动作 | 效果 | 代价 |
|---|---|---|
| **合并小导入**（20 次 × 1 万 → 2 次 × 10 万） | 直接减少 rowset 产生量 10 倍 | 改上游调度 |
| 降低导入频率 / 错峰 | 平滑 compaction 压力 | 数据延迟 |
| 单次导入数据量 > memtable 阈值（100MB/tablet） | 一次导入内部就多次 flush，仍只 1 个 rowset，但 segment 更大、更少 | 需要更大批量 |

### ② compaction 产能不足

```properties
base_compaction_num_threads_per_disk=1        # → 2/3（按 CPU 核数，别超过磁盘数太多）
cumulative_compaction_num_threads_per_disk=1  # → 2/3
max_compaction_concurrency=-1                 # -1=自动；可显式设
compaction_max_memory_limit_percent=100       # compaction 可用的内存池占比
compaction_memory_limit_per_worker=2147483648 # 单 worker 2GB
```

⚠️ **如果瓶颈是磁盘 IO，加线程只会让磁盘更堵**。先看 `*_compaction_task_byte_per_second` 是否卡在盘的上限。

### ③ 表设计问题（score 高的真正原因）

| 症状 | 根因 | 处理 |
|---|---|---|
| 单 tablet 只有几 MB，但 rowset 数很高 | 桶数过多 / 分区过小 | `buckets ≈ 单分区数据量 / 1GB`，取 BE 数整数倍 |
| 单 tablet 几十 GB，一次 compaction 跑很久 | 桶数过少 | 加桶数（新分区） |
| 索引多 → segment 大 → 每次合并 IO 更重 | BITMAP / NGRAMBF / GIN 写放大 | 用 `INDEX_DISK` 量化，砍掉低价值索引 |

## 3.3 手动干预

```sql
-- 触发一次手动 compaction（可指定表，也可指定 tablet 列表）
ALTER TABLE demo_db.detail_order_dup_demo COMPACT;
ALTER TABLE demo_db.detail_order_dup_demo BASE COMPACT;
ALTER TABLE demo_db.detail_order_dup_demo CUMULATIVE COMPACT;
```

语法依据：`StarRocks.g4:1018` → `(BASE | CUMULATIVE)? COMPACT (identifier | identifierList)?`

## 3.4 一张检查清单（照着做）

```bash
# 1) 有没有真在干活？
grep -c "start compaction" be.INFO           # 最近窗口内的任务数
grep "pick tablet" be.INFO | tail -5         # 最近被选中的 score / 版本范围

# 2) 队列是否堆积
curl -s http://<be>:8040/metrics | grep -E "wait_|running_.*compaction"

# 3) 产能是否被 IO 卡住
curl -s http://<be>:8040/metrics | grep -E "compaction_task_byte_per_second"

# 4) 表设计是否合理
mysql> SHOW TABLETS FROM db.tbl;                            # VersionCount 分布
mysql> SELECT TABLET_ID, NUM_ROWSET, NUM_SEGMENT, DATA_SIZE, INDEX_DISK
       FROM information_schema.be_tablets ORDER BY NUM_ROWSET DESC LIMIT 20;

# 5) rowset 数是否快撞上限（tablet_max_versions=1000，限的是 count 不是版本号）
grep -i "reached_max_versions" be.INFO
```

| 检查结果 | 结论 |
|---|---|
| `wait` 一直 > 0 | 加线程/内存，或降低产生速度 |
| `byte_per_second` 低于磁盘能力 | 瓶颈在 CPU（压缩/编码）或内存不足 |
| `VersionCount` 最大 > 50 且不降 | 有 tablet 长期没被压到，单独排查它 |
| 单 tablet `DATA_SIZE` < 100MB | 表设计问题，优先改桶数 |

---

# 4. 面试速答

**Q：`tablet_base_max_compaction_score` 是历史峰值吗？**
不是。它是**当前时刻**扫描出的最高分，且没有候选时不会归零（代码里有 TODO 注释专门说明这点）。

**Q：score 怎么算？**
`segment_num`（该层 rowset 的 compaction_score 之和）+ 数据量加成（DUP 系数 2、非 DUP 还含 `(segment_num-1)*2`），
再按 `level_multiple*3 + segment_num` 归一化，加层级加成；版本数超过 90% 时 ×2。

**Q：什么时候真的发起 compaction？**
一层的 `segment_num ≥ 5`（`min(5, level_multiple)`）且该层 score 最高，且版本连续；
首行是 version 0 就是 base，否则 cumulative。另外 24 小时没做过 base、delete 谓词过多会强制 base。

**Q：size-tiered 解决什么问题？**
避免"一个大 rowset 每次都被重写"。它按大小分层，只合并同层相近大小的 rowset，DUP 表用 10 倍层距、更激进。

**Q：score 一直很大怎么办？**
先确认不是指标粘住旧值；再分三种根因：产生速度太快（合并小导入）、产能不足（加线程/内存，但 IO 瓶颈时无效）、
表设计不合理（桶数/单 tablet 大小/索引）。急用可 `ALTER TABLE ... COMPACT` 手动触发。
