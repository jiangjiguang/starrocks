# 6 · Compaction 详解：原理 / 触发 / 资源 / 指标 / 健康判断

> 依据：SR 3.3.6 源码 + 本次 compaction 实测日志（含内网信息，原始日志已移出归档）
> （三台 BE 的实测日志、导入前后快照、20 轮导入结果；原始日志已移出归档）。
> 场景：`detail_order_dup_demo`（DUP 表，10 桶 × 3 副本），20 轮 × 1 万行。

---

## 0. 结论速览

| 问题 | 一句话答案 |
|---|---|
| compaction 干啥 | 把多个 rowset（每个版本一个）**合并成更少、更大的 rowset 并重写 segment**，控制版本数与文件碎片 |
| 触发条件 | size-tiered 策略 + 事件驱动：单 tablet 的候选 rowset 达阈值（默认 **5**）且 score 够，就排任务；`tablet_max_versions=1000` 是硬上限 |
| 有资源组限制吗 | **没有**。compaction 走独立线程池与独立内存配额，**不受 workgroup（资源组）约束** |
| 常用指标 | `tablet_{base,cumulative,update}_max_compaction_score` 为核心，配 `wait_*/running_*_task_num` 与耗时/速率 |
| 怎么看表正常 | `VersionCount` 稳态在 3~5、`score` 长期低位、`wait` 队列为 0；接近 `max_versions` 或 score 长期高位 = 异常 |

---

## 1. compaction 是干啥的

### 1.1 为什么需要它

明细表**每次导入 = 每个命中 tablet 新增 1 个 rowset**（版本 +1）。不合并的话：

| 问题 | 后果 |
|---|---|
| 版本/rowset 越来越多 | 查询要合并读（merge-on-read）的版本变多，扫描变慢 |
| 文件碎片 | 每个 rowset 若干小 segment，元数据与打开开销上升 |
| rowset 数（VersionCount）无上限 | 迟早撞上 `tablet_max_versions`（默认 1000），写入被拒 |

compaction 就是**在后台把这些小 rowset 合并成大的**，同时重写 segment（重排、重编码、重新压缩）。

### 1.2 三种类型

| 类型 | 范围 | 适用 |
|---|---|---|
| **base** | 从 **version 0** 开始，把历史全部合并成一个 | 老数据碎片多；小表更划算 |
| **cumulative** | 只合并最近一段 delta（不含 version 0） | 大表日常增量 |
| **update** | 主键表专用（delete vector / row store） | PK 表 |

### 1.3 本次实测（日志原文）

```text
15:41:52.027339 compaction_task.cpp:39]
start compaction. task_id:1, tablet:135216, algorithm:VERTICAL_COMPACTION,
compaction_type:base, compaction_score:49, output_version:[0-11], input rowsets size:11

15:41:52.061877 compaction_task.cpp:137]
compaction finish. status:OK, ... compaction_type:base, output_version:[0-11],
elapsed_time:33930 us, input_rowsets_size:327960, input_segments_num:9,
input_rowsets_num:11, input_rows_num:8171, output_num_rows:8171, merged_rows:0
```

读法：

| 字段 | 值 | 含义 |
|---|---|---|
| `input_rowsets_num` | 11 | 合并了 11 个 rowset |
| `input_segments_num` | 9 | 这些 rowset 里共 9 个 segment |
| `output_version` | `[0-11]` | 合并后一个 rowset 覆盖版本 0~11 |
| `elapsed_time` | 34ms | 小表很快 |
| **`merged_rows`** | **0** | ⚠️ **明细表 compaction 不去重** |
| `output_num_rows` | 8171 = input_rows_num | 行数一点没少 |

> **面试点**：DUP 表的 compaction **只合并文件、不去重**（`merged_rows: 0`）。
> 去重只发生在聚合表/主键表的聚合阶段，与 compaction 无关。

## 2. 触发条件

### 2.1 调度：两层

| 层 | 机制 | 配置 |
|---|---|---|
| 定时兜底 | 各自周期的 daemon 扫描 | `cumulative_compaction_check_interval_seconds=1`、`base_compaction_check_interval_seconds=60` |
| **事件驱动** | 导入/更新后触发一轮检查 | `enable_event_based_compaction_framework=true`（默认） |

这就是为什么本次两波 compaction 间隔 **30 秒**（不是 60 秒的定时）：是事件驱动的。

### 2.2 选择策略：size-tiered（默认开启）

| 配置 | 默认 | 作用 |
|---|---|---|
| `enable_size_tiered_compaction_strategy` | true | 用 size-tiered 选候选 |
| `size_tiered_level_num` | 7 | 分成几个大小层 |
| `size_tiered_level_multiple` | 5 | 层间倍数（`_dupkey` 变体为 **10**，DUP 表用这个） |
| `size_tiered_min_level_size` | 131072 (128KB) | 最小层大小 |

流程：按 rowset 大小分层 → 从某一层挑出候选集 → **候选集包含 version 0 就是 base，否则 cumulative** → 算 score → 够阈值就提交任务。

### 2.3 阈值（默认值）

| 配置 | 默认 | 含义 |
|---|---|---|
| `min_base_compaction_num_singleton_deltas` | **5** | base 至少这么多 rowset 才做 |
| `max_base_compaction_num_singleton_deltas` | 100 | 一次最多合并这么多 |
| `min_cumulative_compaction_num_singleton_deltas` | **5** | cumulative 的同一门槛 |
| `max_cumulative_compaction_num_singleton_deltas` | 500 | 一次最多合并 500 个 |
| **`tablet_max_versions`** | **1000** | 单 tablet 的 **rowset 数（VersionCount）** 硬上限，超了写入被拒（`delta_writer.cpp:186` 用的是 `version_count()`） |
| `min_compaction_failure_interval_sec` | 120 | 失败后退避 |
| `max_compaction_concurrency` | -1 | -1 = 按磁盘数自动 |

### 2.4 score 怎么来（定性）

```cpp
// size_tiered_compaction_policy.cpp:87
double score = segment_num;                        // 基础分 = segment 数
score += ... (total_size - level_size) / level_size * 2;   // 大小跨层的加成
score = std::min(level_multiple * 3 + segment_num, score); // 归一化上限
score += level_bonus;
```

**score 是「segment 数 + 大小/层级加成」的复合值，不是行数也不是字节数**。
本次实测：11 个 segment → score **49**（第一波）、10 个 → **27.2**（第二波）。

### 2.5 本次实测的两波节奏（关键证据）

| BE | 第一波 | 第二波 |
|---|---|---|
| node-d | 15:41:50，`v0-10`，10 个 rowset | 15:42:20，`v0-19`，10 个 |
| node-a | 15:41:52，`v0-11`，11 个 | 15:42:22，`v0-20`，10 个 |
| node-c | 15:41:56，`v0-12`，12 个 | 15:42:26，`v0-21`，10 个 |

三件事一目了然：

1. **三台 BE 的时间、版本边界都不同** → compaction 是**副本级、BE 本地调度**；
2. 每台都是「到点就把当前所有 rowset 压成一个」（base）；
3. 各副本压到的版本不同，才导致快照时 `VersionCount` 是 3/4/5（见 [5_2 篇](5_2-rowset与compaction实测.md)）。

### 2.6 为什么本次全是 base、没有 cumulative

表只有 170KB/tablet、rowset 都很小，size-tiered 认为「把 version 0 起全部压成一个」更划算，于是每次都选了 base。
**base / cumulative 不是由"新旧"决定的，而是由策略按大小层算出来的。**

## 3. compaction 受资源组限制吗？——不受

### 3.1 三条独立链路

| 资源 | compaction | 导入/查询 pipeline |
|---|---|---|
| **CPU** | 独立线程池：`{base,cumulative,update}_compaction_num_threads_per_disk`（默认各 **1**，按磁盘） | workgroup 的 driver executor |
| **内存** | 独立配额与 tracker：`compaction_memory_limit_per_worker=2GB`、`compaction_max_memory_limit=-1`、`compaction_max_memory_limit_percent=100` | workgroup mem tracker（查询池 × 百分比） |
| **并发** | `max_compaction_concurrency`（-1 自动）/ `manual_compaction_threads=4` | workgroup `concurrency` |

日志侧证据：BE 的 `daemon.cpp` 内存统计把 compaction 单列一栏，**与 query_pool / load 并列**：

```text
Current memory statistics: process(N), query_pool(N), load(N), metadata(N),
compaction(N), schema_change(N) ...
```

本版本的 `config.h` 里**没有任何 cgroup 相关配置**，也没有 compaction 与 cgroup 的绑定。

### 3.2 所以

> **给导入配一个很小的资源组，压不住 compaction 的 CPU 与磁盘 IO。**
> 「导入把机器打挂」通常不是 pipeline 抢 CPU，而是 **compaction 在后台把磁盘/IO 打满**。

这解释了为什么生产上「峰值导入期间集群变慢」——限制写入并发只是缓兵，真正要做的是
控制**单 tablet 数据量、rowset 产生速度、索引数量**。

### 3.3 真要限制 compaction 只能调这些

```properties
base_compaction_num_threads_per_disk=1        # 每盘 base 线程
cumulative_compaction_num_threads_per_disk=1  # 每盘 cumulative 线程
max_compaction_concurrency=-1                 # 全局并发（-1 自动）
compaction_memory_limit_per_worker=2147483648 # 单 worker 2GB
compaction_max_memory_limit_percent=100       # 内存池占比
```

（都是 BE 级配置，改了要重启或确认是否 mutable。）

## 4. 常用观测指标

### 4.1 BE `/metrics`（`curl -s http://<be>:8040/metrics | grep compaction`）

| 类别 | 指标 | 用途 |
|---|---|---|
| **分数（最重要）** | `tablet_base_max_compaction_score` | base 压力 |
| | `tablet_cumulative_max_compaction_score` | 日常增量压力 |
| | `tablet_update_max_compaction_score` | 主键表 |
| 队列 | `wait_base_compaction_task_num` / `wait_cumulative_...` | **等待中的任务数（>0 且持续 = 跟不上）** |
| 运行 | `running_base_compaction_task_num` / `running_cumulative_...` / `running_update_...` | 正在跑几个 |
| 耗时 | `base_compaction_task_cost_time_ms` / `cumulative_...` / `update_..._ns` | 单任务耗时 |
| 吞吐 | `base_compaction_task_byte_per_second` / `cumulative_...` | 合并速率 |

### 4.2 SQL 侧

```sql
-- 每个 tablet 的 rowset 数与段数
SELECT TABLET_ID, NUM_ROWSET, NUM_SEGMENT, NUM_ROW, DATA_SIZE, INDEX_DISK
FROM information_schema.be_tablets ORDER BY NUM_ROWSET DESC LIMIT 20;

-- 版本数（= rowset 数的另一视角）
SHOW TABLETS FROM db.tbl;

-- 内存里 compaction 占多少（BE 日志 daemon 行）
```

### 4.3 日志关键字

```bash
grep -i "start compaction"   be.INFO   # 任务开始（含 score / output_version / input rowsets）
grep -i "compaction finish"  be.INFO   # 结果（含 elapsed / merged_rows / 字节）
grep -i "pick tablet"        be.INFO   # 被选中的候选（含 score / segment_num / reached_max_versions）
grep -i "Could not perform"  be.INFO   # 选不出可合并的（通常是正常）
```

### 4.4 注意：本地表不能用 `SHOW PROC '/compactions'`

那个 proc 走 `CompactionMgr.getHistory()`，只对**存算分离（lake）表**有数据；
本地表永远 `Empty set`（见 [5_1 篇](5_1-阶段B执行清单.md)）。

## 5. 怎么判断一张表是否正常

### 5.1 六条判据

| # | 判据 | 健康 | 异常信号 |
|---|---|---|---|
| 1 | `VersionCount`（`SHOW TABLETS`） | 稳态 **3~5**（本次实测） | 单调上涨不回落；接近 `tablet_max_versions`(1000) |
| 2 | `max_compaction_score` | 低且平稳 | 长期高位（如 >100）且不下降 |
| 3 | `wait_*_compaction_task_num` | **0** | 持续 >0，说明任务排不上 |
| 4 | 单 tablet 数据量 | 100MB ~ 10GB 量级 | 只有几 MB（桶太多/分区太小 → compaction 空转） |
| 5 | compaction 失败 | 无 | 日志出现失败 + `min_compaction_failure_interval_sec`(120s) 退避 |
| 6 | 写入指标 | `CloseWaitTime` 平稳 | 持续上升（commit 被 compaction 抢 IO 拖慢） |

### 5.2 本次实测的「健康基线」（可以当参照）

| 指标 | 实测值 |
|---|---|
| 单 tablet 行数 | 19,229 ~ 21,020（倾斜 8.9%） |
| 单 tablet 数据量 | 165 ~ 178 KB |
| `VersionCount` | 3 / 4 / 5（三台 BE 各一档） |
| 一次 base compaction | 输入 10~12 个 rowset，34~53ms，输出 1 个 rowset |
| `merged_rows` | **0**（DUP 不去重） |
| 每次导入耗时 | 516 ~ 1620ms，均值约 800ms，**不随 rowset 增长** |

### 5.3 三种典型异常对照

| 现象 | 根因 | 处理 |
|---|---|---|
| `score` 高、`wait` 队列涨、`VersionCount` 持续上涨 | compaction 产能不足 | 加 `*_num_threads_per_disk`、加 `compaction_max_memory_limit_percent`、降低写入频率 |
| 单 tablet 只有几 MB 但 `VersionCount` 高 | 桶数过多 / 分区过小 | 减少桶数（`单分区数据量/1GB`），或增大单分区数据量 |
| compaction 频繁但 `merged_rows` 一直 0、数据量不长，查询仍慢 | 索引写放大（BITMAP/NGRAMBF/GIN） | 精简索引；用 `INDEX_DISK` 量化后做取舍 |

### 5.4 一条 SQL 快速体检

```sql
SELECT
  COUNT(*)                              AS tablet_num,
  MAX(NUM_ROWSET)                       AS max_rowsets,
  AVG(NUM_ROWSET)                       AS avg_rowsets,
  SUM(NUM_SEGMENT) / COUNT(*)           AS avg_segments,
  SUM(DATA_SIZE) / COUNT(*) / 1048576   AS avg_mb,
  SUM(INDEX_DISK) / 1048576             AS index_mb
FROM information_schema.be_tablets
WHERE TABLET_ID IN (SELECT TABLET_ID FROM ...);   -- 按需过滤到某张表的 tablet
```

判读：`max_rowsets` 远超 10、`avg_mb` 很小 → compaction 在空转，问题在桶数/分区设计，不在 compaction 本身。

## 6. 面试问答

**Q1：compaction 会去重吗？**
DUP 表**不会**。本次日志 `merged_rows: 0`、`output_num_rows == input_rows_num`。
去重发生在聚合表/主键表的聚合阶段，不是 compaction 的职责。

**Q2：base 和 cumulative 怎么选？**
不是按新旧，而是 size-tiered 策略按 rowset 大小分层；**候选集包含 version 0 就是 base**，否则 cumulative。
小表几乎总是走 base（把历史一起压掉更划算），所以本次 20 轮里全是 base。

**Q3：三个副本的 compaction 会同步吗？**
不会。副本级、BE 本地调度。本次三台 BE 分别在 15:41:50 / :52 / :56 触发，压到的版本是 0-10 / 0-11 / 0-12——
**同一 tablet 的三个副本 rowset 数可以不同**（3/4/5），但对外 `Version` 一致（23）。

**Q4：compaction 占用资源会挤占查询吗？**
会挤占**磁盘 IO 和 CPU 缓存**，但**不受资源组约束**：它走独立线程池（每盘每类型 1 个）与独立内存配额（2GB/worker）。
所以「查询被 compaction 拖慢」不能用资源组解决，只能调 compaction 线程数或改善表设计。

**Q5：怎么判断一张表该做 compaction 了？**
看 `tablet_*_max_compaction_score` 与 `wait_*_task_num`；SQL 侧看 `VersionCount` 与 `NUM_SEGMENT`。
`VersionCount` 稳态 3~5 是健康，单调上涨说明产能跟不上。

**Q6：`VersionCount` 会不会无限涨？**
不会无限。`min_*_num_singleton_deltas`(5) 到点就合；`tablet_max_versions`(1000) 是**rowset 数**的硬上限（不是版本号），超了写入会被拒。

# 7. score 达到多少会触发 compaction？

## 7.1 结论：**没有「score ≥ X 就触发」的阈值**

这是一个需要纠正的问法。真正的准入条件是「**层内 segment 数 ≥ 5**」，score 只用来**排优先级**。

判定顺序（`size_tiered_compaction_policy.cpp`）：

```cpp
// ① 准入：这一层里 rowset 的 compaction_score 之和，必须够 min_compaction_segment_num
min_compaction_segment_num = std::max(2L,
    std::min(config::min_cumulative_compaction_num_singleton_deltas,  // 5
             _level_multiple));                                       // DUP = 10
// → max(2, min(5,10)) = 5

if (selected_level->segment_num >= min_compaction_segment_num) {
    *input_rowsets = selected_level->rowsets;     // 这一层才有资格
}

// ② 选择：在合格层里挑 score 最高的
selected_level = *priority_levels.begin();        // LevelComparator 按 score 降序
```

| 概念 | 作用 | 阈值 |
|---|---|---|
| `segment_num`（层内各 rowset 的 compaction_score 之和） | **准入门槛** | **≥ 5**（DUP） |
| `score` | **排序优先级**（谁先被压） | 无阈值，越大越靠前 |

**反例（说明为什么"看 score 阈值"会误判）**：
一层里只有 3 个 rowset，但大小悬殊 → 数据加成把 score 顶到几十；
它的 `segment_num = 3 < 5`，**照样不会被选中**。所以「score 很高但一直不触发」是正常现象。

## 7.2 两个会改变这个判断的变量

| 变量 | 效果 |
|---|---|
| `reached_max_version`（候选 rowset > `tablet_max_versions × 0.9` = 900） | `score *= 2`，让它**排得更靠前**，但准入仍要过 segment ≥ 5 |
| `min_cumulative_compaction_num_singleton_deltas` 调大 | 准入门槛变高（`min(该值, level_multiple)`） |

> 注意：`level_multiple` 对 DUP 是 10，所以 `min(5,10)=5`；
> 如果你把 `min_cumulative_compaction_num_singleton_deltas` 调到 **12**，DUP 表的门槛是 `min(12,10)=10`，不是 12。

## 7.3 传统策略下的差异（供对照）

当 `enable_size_tiered_compaction_strategy=false` 时走 `DefaultCumulativeBaseCompactionPolicy`，
那里确实是「score 阈值」语义：

```cpp
if (compaction_score >= config::min_cumulative_compaction_num_singleton_deltas) return true;
if (rowsets.front()->start_version() == _tablet->cumulative_layer_point())   return true;
```

---

# 8. base 和 cumulative 的触发条件

## 8.1 默认策略（size-tiered，3.3 默认开启）

**两者用同一套准入规则，区别只在候选集合从哪开始**：

```
同一 tablet 的全部 rowset
  → 按大小分层
  → 某层 segment_num ≥ 5 且 score 最高
  → 看这层第一个 rowset 的 start_version：
         == 0  → BASE_COMPACTION
         != 0  → CUMULATIVE_COMPACTION
```

```cpp
if (_rowsets[0]->start_version() == 0) _compaction_type = BASE_COMPACTION;
else                                   _compaction_type = CUMULATIVE_COMPACTION;
```

### 会被强制判为 base 的四种情况

| 触发条件 | 出处/配置 |
|---|---|
| 距上次 base 超过 24h | `base_compaction_interval_seconds_since_last_operation=86400` |
| delete 谓词数量 ≥ `tablet_max_versions/10`（=100） | 避免读放大 |
| 候选集合里包含 delete version | 删除必须靠 base 收敛 |
| 手动 `ALTER TABLE t BASE COMPACT` | SQL 显式指定 |

### 会被跳过（不压）的情况

| 情况 | 说明 |
|---|---|
| DUP 表存在超大且不重叠的 base rowset（> `max_segment_file_size × 0.8`）且非强制 base | 避免每次导入都重写大文件 |
| 候选只有 `[0-1]`（空）+ `[2-y]` | 空 base rowset，没必要压 |
| 版本不连续 | 直接返回 `NotFound` |

## 8.2 传统策略（size-tiered 关闭时）的分别触发

| 类型 | 触发条件 |
|---|---|
| **cumulative** | `compaction_score >= min_cumulative_compaction_num_singleton_deltas`（5），**或** 候选首行的 `start_version == cumulative_layer_point` |
| **base** | 候选 > 1 且不是「[0-1] 空 + [2-y]」特例；按 `cumulative_layer_point` 之前的所有 rowset 计算 |
| 两者都成立时 | **比 score**：`_cumulative_score >= _base_score` 选 cumulative，否则 base |

## 8.3 两种策略对照

| | size-tiered（默认） | 传统策略 |
|---|---|---|
| base/cumulative 怎么分 | 看层首版本是否 0 | 分别算候选，再比 score |
| 门槛 | 层内 segment_num ≥ 5 | cumulative: score ≥ 5；base: 特例排除后即可 |
| 优点 | 避免反复重写大 rowset，降写放大 | 逻辑直观，小表行为可预测 |
| 缺点 | 参数多、行为不够直观 | 大 rowset 会被反复重写 |

## 8.4 本次实测的印证

20 轮导入的日志里**全是 base**，原因不是"数据老"，而是：
每次挑选到的层都包含了 version 0（第一波 `output_version:[0-11]` 就是 0 起），
按上面的规则就判成 base。等表变大、base rowset 超过阈值被跳过之后，才会开始出现 cumulative。