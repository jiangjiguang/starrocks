# 6 · Compaction（主键表）

> 对照：[明细表 6-compaction](../1-SR明细表写入原理与详细流程/6-compaction.md)。
> 依据：SR 3.3.6 源码 + 本次实测日志（20 轮 × 1 万行；原始日志已移出归档）。
> **这是两种表模型差别最大的一章。**

---

## 0. 三句话结论

1. **主键表走 `update compaction`**，不是明细表的 base / cumulative。
2. **它被 120 秒/tablet 节流**：20 轮在 40 秒内跑完，每个 tablet 只来得及压 1 次。
3. **它的输出经常是 0 行**——因为被合并的旧版本全部已被新版本覆盖，合并结果就是"什么都没有"。

## 1. 为什么主键表需要一种新的 compaction

| | 明细表 | 主键表 |
|---|---|---|
| 同 key 多版本 | 全部有效 | 只有最新有效，其余是垃圾 |
| 合并时 | 数据搬家 + 压缩 | **还要判断哪些行该丢**、并维护主键索引与 delvec |
| 输出 | 一定有数据 | **可能是 0 行**（全部被覆盖） |

所以主键表的合并不是"把 rowset 拼起来"，而是"**按 key 去重 + 重建索引**"。

## 2. 实测：一个 tablet 的两次 compaction

`tablet 135922`（单副本视角）：

```text
10:48:34.218  tablet_updates.cpp:3050] update compaction start tablet:135922 version:3
              score:0 merge levels:-1 pick:1/valid:2/all:2 0
              #pick_segments:1 #valid_segments:2 #rows:1046->0 bytes:40.08 KB->0(estimate)

10:48:34.218  tablet_updates.cpp:2459] apply_compaction_commit finish tablet:135922 version:3.1
              total del/row:0/1046 0% rowset:2 #row:0 #del:0 #delvec:0 duration:0ms

10:50:44.267  tablet_updates.cpp:3050] update compaction start tablet:135922 version:21
              score:0 merge levels:-1 pick:19/valid:20/all:20 1,2,3,...,19
              ...

10:50:44.268  tablet_updates.cpp:2459] apply_compaction_commit finish tablet:135922 version:21.1
              ...
```

| 时点 | 输入 | 输出 | 说明 |
|---|---|---|---|
| 10:48:34 | pick 1 / valid 2 | **0 行** | 只有 1 个 rowset 已全被覆盖 |
| 10:50:44 | pick 19 / valid 20 | 0 行 | 导入结束后的一次大清理 |

**两次间隔 2 分 10 秒**，正好对上配置：

```cpp
// be/src/config.h:332
CONF_mInt32(update_compaction_per_tablet_min_interval_seconds, "120");   // 每 tablet 2 分钟
```

## 3. 触发条件

与明细表的 size-tiered 完全不同，update compaction 关心的是「**哪些 rowset 的 key 已经全部被覆盖**」：

| 条件 | 说明 |
|---|---|
| 存在"全被覆盖"的 rowset | 它的所有 key 在新版本里都能找到 → 整段可以丢弃 |
| 距上次 compaction ≥ **120s** | `update_compaction_per_tablet_min_interval_seconds` |
| 检查间隔 | `update_compaction_check_interval_seconds = 10s` |
| 单次输入上限 | `update_compaction_size_threshold = 256MB` |
| 单次结果上限 | `update_compaction_result_bytes = 1GB` |
| 删除比例阈值 | `update_compaction_ratio_threshold = 0.5` |

日志里的 `pick:19/valid:20/all:20`：

| 数 | 含义 |
|---|---|
| `pick:19` | 本次选中的 rowset 数（19 个全被覆盖） |
| `valid:20` | 当前有效 rowset 数 |
| `all:20` | 当前全部 rowset 数 |

## 4. 为什么快照里 VersionCount 是 18~20

时间线：

```
10:48:26  r01 开始导入
10:48:34  第一次 update compaction（pick 1/2）      ← 导入中
   ... 19 轮导入，每轮 +1 个 rowset ...
10:49:28  r20 结束，version = 21，rowset ≈ 20
10:50:44  第二次 update compaction（pick 19/20）    ← 导入结束后 76 秒
```

而 `data_2.txt` 的快照是在 **10:49:3x**（导入刚结束时）采的，
所以看到的是"20 个 rowset 还没被清理"的状态——**不是 compaction 没发生，而是还没轮到这个 tablet**。

## 5. 与明细表 compaction 的全面对照

| 维度 | 明细表 | 主键表 |
|---|---|---|
| 类型 | base / cumulative | **update compaction** |
| 选择策略 | size-tiered（按大小分层） | 按"是否全部被覆盖"挑选 |
| 准入门槛 | 层内 segment 数 ≥ 5 | 存在全被覆盖的 rowset + 距上次 ≥120s |
| 节流 | 无 | **每 tablet 120 秒** |
| 输出 | 合并后的数据 | **可能 0 行** |
| 是否维护索引 | 否 | **是**（重建主键索引、更新 delvec） |
| 实测频率 | 20 轮内多次（每个 tablet `VersionCount` 收敛到 3~5） | 20 轮内**每个 tablet 2 次** |
| 实测输出 | 有数据 | `#row:0`（全丢） |

## 6. 回收链：垃圾行什么时候真正消失

```
① 导入覆盖            → apply 打删除标记（delvec 增长，物理数据还在）
② update compaction    → 被全覆盖的 rowset 合并成 0 行
③ 0 行 rowset 移除    → 磁盘释放，VersionCount 下降
```

我们的实测卡在 ② 之前：快照时 94% 的物理行是垃圾（18,828/19,874），
它们要等 10:50:44 那次 `pick:19/valid:20` 之后才被回收。

## 7. 观察指标

```bash
# ① BE 指标（主键表专有）
curl -s http://<be>:8040/metrics | grep -i "update_compaction"
#   update_compaction_outputs_total
#   update_compaction_duration_us
#   update_compaction_outputs_bytes_total

# ② 日志
grep "update compaction start" be.INFO
grep "apply_compaction_commit finish" be.INFO
grep "pick:" be.INFO | tail -5          # 看 pick/valid/all 的比例

# ③ SQL 侧（本地表看不到 compaction 历史，只能看结果）
SHOW TABLETS FROM db.tbl;                # VersionCount 是否在降
SELECT TABLET_ID, NUM_ROWSET, NUM_SEGMENT, NUM_ROW, DATA_SIZE
FROM information_schema.be_tablets;
```

> 注意：`SHOW PROC '/compactions'` 对**本地表永远为空**（它只服务存算分离表），
> 主键表也一样——这一点与明细表相同。

## 8. 面试问答

**Q1：主键表的 compaction 和明细表有什么区别？**
类型不同（update vs base/cumulative）、触发不同（按"全被覆盖"vs 按大小分层）、
输出不同（可能 0 行 vs 一定有数据）、节流不同（120s/tablet vs 无）。

**Q2：为什么主键表的 compaction 输出 0 行？**
被合并的 rowset 里所有 key 都能在新版本里找到 → 全部失效 → 合并结果就是空。
日志 `#rows:1046->0`、`#row:0` 就是这个意思。

**Q3：为什么 20 轮后 VersionCount 还有 20 个？**
update compaction 每 tablet 120 秒才做一次，20 轮只跑了 40 秒，
大部分 tablet 只压过一次；剩下的要等导入结束 2 分钟后才清。

**Q4：会一直堆积吗？**
不会。只要导入停下来，120 秒后每个 tablet 都会被允许再压一次，
一次 `pick:19/valid:20` 就能把 19 个 rowset 收掉。

**Q5：主键表有没有 base compaction？**
本地主键表的主力是 update compaction；base/cumulative 主要服务明细/聚合/唯一表。
（存算分离表的机制又是另一套。）

**Q6：怎么判断主键表 compaction 跟不上？**
看 `VersionCount` 是否长期等于版本数（说明一直没合并）、
`total del/row` 的比例是否持续走高（垃圾占比上升）、
以及 `update_compaction` 相关指标是否有积压。

# 9. 关于 VersionCount 的四个问题

## 9.1 为什么明细表的 VersionCount 是 3~5，主键表却是 18~20？

**先明确概念**：`VersionCount` = 该 tablet 当前持有多少个 rowset（`TabletMeta::version_count()` = `_rs_metas.size()`），
不是版本号。它与 `Version` 的区别：

| 列 | 含义 | 特性 |
|---|---|---|
| `Version` | 当前最大版本号（最新 publish 到哪） | **只增不减** |
| `VersionCount` | 还残留几个 rowset 段 | 随 compaction **增减** |

两张表都导入了 20 轮（`Version` 都 +20），但 `VersionCount` 差 4 倍，原因三条：

| 因素 | 明细表 | 主键表 |
|---|---|---|
| compaction 类型 | base / cumulative | update compaction |
| **节流** | **无**（到 5 个就压） | **每 tablet 120 秒** |
| 20 轮耗时 | 40 秒 | 40 秒 |
| 结果 | 压了多次 → **3~5** | 只压 1 次 → **18~20** |

实测主键表同一 tablet 的两次 compaction：`10:48:34` 与 `10:50:44`，**间隔 2 分 10 秒**，
正好卡在 `update_compaction_per_tablet_min_interval_seconds = 120` 上。

**重要**：18~20 只是"导入刚结束那一刻"的瞬时值。导入停下 76 秒后那次 `pick:19/valid:20`
会把 19 个旧 rowset 一次收掉，`VersionCount` 会掉到 2 左右。

> 判读技巧：看 **`VersionCount / Version` 的比值**。明细表 5/23 ≈ 0.22（合并跟得上），
> 主键表 20/21 ≈ 0.95（几乎没合并）。

## 9.2 "节流"是什么意思？

**定义**：同一个 tablet 两次 compaction 之间，**必须间隔的最短时间**。

```cpp
// be/src/common/config.h:332
CONF_mInt32(update_compaction_per_tablet_min_interval_seconds, "120");   // 每 tablet 2 分钟
```

控制点：一次 compaction 结束后会设置

```cpp
_last_compaction_time_ms = UnixMillis() + rand() % 10000;   // 额外 0~10 秒随机抖动
```

抖动的作用是**避免同一张表的多个 tablet 同时开始压缩**（那会把磁盘 IO 打满）。

**为什么需要节流**：update compaction 要读主键索引、重写数据、更新 delvec，
代价比明细表的 base compaction 高得多。如果每批导入都触发，它会和导入本身抢 IO/CPU。

**代价（本次实测暴露的问题）**：高频小批量导入时，垃圾回收严重滞后——
20 轮 40 秒跑完，只够压 1 次，于是快照时 94% 的物理行都是被覆盖的垃圾。

## 9.3 触发门槛里的"存在全被覆盖的 rowset"是什么意思？

代码里的判定（`tablet_updates.cpp` 挑选候选时）：

```cpp
if (stat.num_rows == stat.num_dels) {
    // 这个 rowset 的每一行都被删了 → 直接加入 compaction 输入
    info->inputs.push_back(itr->first);
    continue;
}
```

"全被覆盖" = **该 rowset 的每一行都已打上删除标记**（`num_rows == num_dels`），
意味着它的所有 key 都能在更新的 rowset 里找到 → **合并后输出 0 行**。

日志里的证据：

```text
update compaction start tablet:135922 ... #rows:1046->0 bytes:40.08 KB->0(estimate)
```

`#rows:1046->0` 就是"输入 1046 行、输出 0 行"。

对比一下三类 rowset 的处理方式：

| rowset 状态 | 处理 |
|---|---|
| **全部被覆盖**（`num_rows == num_dels`） | **直接进 compaction 输入**（本次的 `pick:19` 就是这种） |
| 部分被覆盖 | 作为候选，按 `score_per_row`（删除密度）排序，受 `update_compaction_result_bytes × 2` 限制 |
| 完全有效 | 不参与 |

## 9.4 `tablet_max_versions` 限的是 VersionCount 还是 Version？

**限的是 `VersionCount`（rowset 个数），不是版本号。**

```cpp
// be/src/storage/delta_writer.cpp:186
if (_tablet->version_count() > config::tablet_max_versions) {
    ...
    auto msg = fmt::format(
        "Failed to load data into tablet {}, because of too many versions, current/limit: {}/{}."
        "You can reduce the loading job concurrency, or increase loading data batch size.", ...);
    return Status::ServiceUnavailable(msg);
}
```

| 项 | 值 |
|---|---|
| 配置 | `tablet_max_versions = 1000` |
| 判定对象 | `version_count()` = **rowset 个数** |
| 超限后果 | 导入被拒（`ServiceUnavailable`），报错文案建议"降并发 / 加大批量" |
| 触发前的保护 | 候选 rowset 数 > `tablet_max_versions × 0.9` 时，`reached_max_version = true`，compaction score ×2 让它优先被压 |

**对我们的意义**：主键表快照时 18~20，离 1000 还很远，完全不危险。
真正危险的是"`VersionCount` 长期贴着 `Version` 涨"（比值接近 1）且不回落。

---

## 9.5 为什么主键表会掉到 2，而明细表稳定在 3~5？

这不是"谁压得更狠"，而是**两者的触发机制根本不是一类**：

| | 明细表（base/cumulative） | 主键表（update compaction） |
|---|---|---|
| 触发依据 | **数量**：某层的 rowset 数达到 5 | **内容**：存在"全被覆盖"的 rowset |
| 导入停止后 | **不再触发**（没到 5 就永远不动） | **120 秒后继续触发**，直到没有可清的 |
| 旧 rowset 的数据 | **永远有效**，必须保留 | 可能**全部失效**，可整段丢弃 |
| 合并输出 | 一定有数据（只是搬家+压缩） | **可以是 0 行** |
| 最终稳定在 | **3~5**（就是阈值决定的锯齿） | **1~2**（只剩最新版本 + 一个空 rowset） |

### 9.5.1 主键表为什么能掉到 2

本场景 20 轮写的是**同一批 key**，所以最新那个 rowset（v21）覆盖了**全部 1046 个 key**，
它之前的 19 个 rowset **每一个都 100% 失效**。于是那一次 compaction：

```text
pick:19/valid:20/all:20  →  输入 19 个 rowset，输出 0 行
```

结果 = 1 个空 rowset（合并产物）+ 1 个最新 rowset = **VersionCount 2**。

> 空 rowset 会被保留但标为 level -1（不占 IO），后续可被顺手合并掉；
> 所以理论上还能进一步降到 1。

**结论**：主键表的稳态由「**是否有覆盖**」决定，与 rowset 数量无关。
只要导入停下来，剩下的旧版本一定会被清干净。

### 9.5.2 明细表为什么停在 3~5

明细表没有"覆盖"，每个 rowset 的**每一行都仍然有效**，compaction 只能搬家、不能丢弃。
它的触发条件是"某层 rowset 数 ≥ 5"：

```
导入继续 → 数量涨到 5 → 压成 1~2 → 再涨到 5 → 再压 ...     （锯齿）
导入停止 → 数量停在 3~5 → 永远不再触发                       （停在锯齿上某一点）
```

所以 3~5 **不是设计目标，而是阈值 5 的副产品**：
既可能停在 3，也可能停在 5，取决于最后一次合并后还剩几个。

### 9.5.3 一个反例：如果主键表写入的是"不同 key"

那情况就反过来了：

- 没有 key 被覆盖 → 没有"全被覆盖"的 rowset → update compaction **无从下手**
- `VersionCount` 会一直涨，直到逼近 `tablet_max_versions = 1000`
- 这时才需要 base/cumulative 那套机制来兜底

**所以更准确的说法是**：

> 主键表能"掉到 2"，是因为「所有旧版本都已失效」这个前提成立；
> 明细表停在 3~5，是因为「所有版本都有效」+「数量阈值 5」这两个前提。

### 9.5.4 一句话对照

| 问题 | 答案 |
|---|---|
| 主键表为什么掉到 2？ | 旧版本全失效 → 一次合并全清 → 只剩最新的 1 个 + 1 个空 rowset |
| 明细表为什么停在 3~5？ | 数据永远有效不能丢 + 触发门槛是 5 → 导入停了就不再压 |
| 哪个更健康？ | 不能这么比：主键表的 2 意味着"垃圾清完了"，明细表的 3~5 意味着"还没到 5 不用压" |

# 10. 关于 VersionCount 停在 3/4/5、部分覆盖与部分列更新

## 10.1 明细表停在 3~5，具体什么时候是 3、4、5？

**答案：取决于「最后一次 base compaction 压到了哪个版本」，残余 = 最新版本 − 合并终止版本 + 1。**

明细表的 base compaction 会**从 version 0 起把整段全部合并成一个**（不是只合 5 个）：

```text
node-d   15:42:20  合并 0-19  → 输出 1 个 rowset
node-a  15:42:22  合并 0-20  → 输出 1 个 rowset
node-c  15:42:26  合并 0-21  → 输出 1 个 rowset
```

导入结束时最新版本是 **23**，于是：

| BE | 合并终止版本 | 残余 rowset 数 | 实测 VersionCount |
|---|---|---|---|
| 38009 | 0-19 | 23 − 19 + 1 = **5** | **5** |
| 10002 | 0-20 | 23 − 20 + 1 = **4** | **4** |
| 38124 | 0-21 | 23 − 21 + 1 = **3** | **3** |

`data2.txt` 里三台 BE 的 `VersionCount` 分别是 5 / 4 / 3，且**每台 BE 上 10 个副本完全一致**——
因为 compaction 是副本级、BE 本地调度的，同一台 BE 上的副本走同一轮扫描。

**所以 3/4/5 是这样来的**：

- 三台 BE 的 compaction **触发时间不同**（15:42:20 / :22 / :26），合并到了不同版本；
- 合并后各自残余"合并之后又进来的 rowset"数量不同 → 3 / 4 / 5。

**理论上可以停在 1~5 中任意值**：导入停止后不会再触发（因为没凑到 5 个），
所以停在锯齿的哪一点就固定在哪里。

## 10.2 没有被完全覆盖就不会触发 update compaction？base/cumulative 对主键表生效吗？

**两个前提都要纠正。**

### ① 部分覆盖也会触发 update compaction

候选是**所有 `compaction_score > 0` 的 rowset**，不分"全失效还是部分失效"，只是**优先级不同**：

```cpp
// tablet_updates.cpp 选候选
if (stat.num_rows == stat.num_dels) {
    // 全部失效：直接进 compaction 输入（最高优先级）
    info->inputs.push_back(itr->first);
} else {
    // 部分失效：进候选池，按"每有效行的删除分"排序
    e.score_per_row = (double)stat.compaction_score / (stat.num_rows - stat.num_dels);
}
```

- `score_per_row` 越大 → 越先被选中（垃圾密度越高越优先）
- 完全有效的 rowset 也可能被选中（score_per_row 小，排在后面）

### ② base / cumulative 对**本地主键表不生效**

代码里是直接跳过的：

```cpp
// tablet_manager.cpp:656  采集 base/cumulative 候选时
if (tablet_ptr->keys_type() == PRIMARY_KEYS) {
    continue;                       // ← 主键表被完全排除
}

// tablet_manager.cpp:752  采集 update compaction 候选时
if (tablet_ptr->keys_type() != PRIMARY_KEYS) {
    continue;                       // ← 只挑主键表
}
```

**所以主键表只有 update compaction，没有 base/cumulative。**

### ③ 那接近 1000 时靠什么？

不是"切换到 base/cumulative"，而是 **update compaction 突破自己的跳过条件**。代码原文（`tablet_updates.cpp:2675`）：

```cpp
if (_apply_version_idx + 2 < _edit_version_infos.size() || _pending_commits.size() >= 2) {
    // has too many pending tasks, skip compaction
    size_t version_count = _edit_version_infos.back()->rowsets.size() + _pending_commits.size();
    if (version_count > config::tablet_max_versions) {
        LOG(INFO) << strings::Substitute(
                "Try to do compaction because of too many versions. tablet_id:$0 "
                "version_count:$1 limit:$2 applied_version_idx:$3 edit_version_infos:$4 pending:$5", ...);
        // ← 注意：这里没有 return，会继续往下执行到"挑 rowset"的逻辑
    } else {
        return -1;
    }
}
```

#### 逐行拆解

**（1）三个状态量先搞清楚**

| 变量 | 含义 |
|---|---|
| `_edit_version_infos` | **版本链**：每个版本记录"该版本包含哪些 rowset" |
| `_apply_version_idx` | **已 apply 到第几个版本**（apply 落后时小于链尾） |
| `_pending_commits` | **已 commit 但还没 apply** 的批次（`map<version, rowset>`） |

正常节奏 commit → publish → apply 基本同步推进；apply 一慢，`_apply_version_idx` 就落后、`_pending_commits` 就堆积。

**（2）条件里的两个信号**

```cpp
if (_apply_version_idx + 2 < _edit_version_infos.size() || _pending_commits.size() >= 2)
```

| 信号 | 含义 | 通俗说法 |
|---|---|---|
| `_apply_version_idx + 2 < size()` | apply 落后 **≥2 个版本** | "还有两三个版本没 apply 完" |
| `_pending_commits.size() >= 2` | 排队待 apply **≥2 个** | "已经排了两个还没处理" |

任一成立 → 视为"待办太多"。

**（3）为什么待办太多要跳过 compaction**

关键在下面这一行（同一函数后半段）：

```cpp
rowsets = _edit_version_infos[_apply_version_idx]->rowsets;   // 只取「已 apply」的视图
```

- compaction 的输入**必须来自已 apply 的版本视图**，不能用还没 apply 的新版本；
- apply 落后时压缩出来的结果基于旧视图，会和主键索引 / delvec 不一致；
- 而且 apply 要写主键索引锁，compaction 也要，两者抢锁会互相拖慢。

所以正常策略是：**先让 apply 追平，再压。**

**（4）`version_count` 的算法很讲究**

```cpp
size_t version_count = _edit_version_infos.back()->rowsets.size() + _pending_commits.size();
```

= **链尾版本的 rowset 数 + 待 apply 的提交数**，
含义是"**如果把 pending 全部 apply 完，这个 tablet 会有多少个 rowset**"——即**预估的未来值**，不是当前值。

**（5）为什么值得为它开例外**

因为两种后果的严重程度差一个量级：

| 情况 | 后果 |
|---|---|
| apply 暂时落后 | 只是延迟，查询会等 apply，能恢复 |
| **版本数超过 1000** | **导入直接被拒**（`delta_writer.cpp:186` 返回 `ServiceUnavailable`），业务受损 |

所以宁可让 compaction 和 apply 抢一下锁，也要先把版本数压下来。

**（6）这个例外不突破什么（最容易误解）**

| 闸门 | 会被突破吗 |
|---|---|
| 120 秒节流（`_last_compaction_time_ms`） | ❌ **不会**——它在函数最前面就 `return -1` |
| "已有未完成 compaction" | ❌ 不会——那一段检查在这个例外**之后** |
| "只有一个输入且无删除" | ❌ 不会——在后面 |
| "PK 分层里没有值得压的层" | ❌ 不会——在后面 |

**换句话说：它只突破"待办太多就跳过"这一条。**

**（7）对排查的实际意义**

这条逻辑解释了一个常见困惑：**"VersionCount 明明很高，为什么不压？"**

```
publish / apply 变慢
     ↓
_apply_version_idx 落后、pending_commits 堆积
     ↓
命中这道闸门 → compaction 被压制（除非版本数超 1000）
     ↓
垃圾行越堆越多 → 磁盘涨、扫描慢 → apply 更慢     ← 正反馈
```

#### 排查顺序

1. 先看 **apply 是否堆积**（`_pending_commits` 数量、`apply_rowset_commit` 耗时）；
2. 再看 **120 秒节流**（是不是刚压过）；
3. 最后才怀疑 compaction 线程/内存不够。

（apply 卡住时，加 compaction 线程没有意义。）

## 10.3 部分覆盖怎么体现？`num_dels` 是什么？

`num_dels` = **该 rowset 里已被打上删除标记的行数**（来自 `RowsetStats`）。

| 状态 | 判定 | 处理 |
|---|---|---|
| 完全有效 | `num_dels == 0` | 排在候选末尾（`score_per_row` 最小） |
| **部分覆盖** | `0 < num_dels < num_rows` | 进候选池，按删除密度排序 |
| 全被覆盖 | `num_dels == num_rows` | **直接进 compaction 输入**，输出 0 行 |

合并时输出行数是**有效行**：

```cpp
size_t new_rows = total_rows_after_compaction + e.num_rows - e.num_dels;
```

这与明细表形成鲜明对比：

| | 明细表 | 主键表 |
|---|---|---|
| 合并输出行数 | **= 输入行数**（`merged_rows:0`，一行不少） | **= 输入 − num_dels**（垃圾被丢弃） |
| 部分失效的行 | 不存在这个概念 | 会被真正删除 |

**所以"部分覆盖"在日志里的体现就是**：
同一批次里既有 `#rows:1046->1046`（全有效，只搬家）也有 `#rows:983->0`（全失效，全丢），
中间态就是 `#rows:N->M`（M < N）。

## 10.4 部分列更新时，行为和全列更新一致吗？

**不一致，而且差异很大。**（本次实验没有覆盖 partial update，以下以源码为准）

| 维度 | 全列更新（本次场景） | 部分列更新 |
|---|---|---|
| key 的"覆盖"含义 | 整行被新版本取代 | 只更新了部分列，**其余列仍是旧值** |
| 旧 rowset 能否整行丢弃 | ✅ 能 | ❌ 不能（丢行会丢掉未更新的列） |
| compaction 输出 | 有效行（去重后） | 需要保留列级 delta，输出更复杂 |
| 特殊开关 | — | `enable_lazy_delta_column_compaction`（默认 true） |

代码里的关键分支：

```cpp
// tablet_updates.cpp 选取候选时
if (info->inputs.size() > 1 && has_partial_update_by_column &&
    config::enable_lazy_delta_column_compaction) {
    break;      // 部分列更新时提前停止，避免过早合并 delta column
}
```

含义：**部分列更新场景下，compaction 会刻意"少合一点"**，
因为把 delta column 合并回主 segment 代价高，而分开存并不影响查询性能。

相关的还有：

| 配置 | 默认 | 作用 |
|---|---|---|
| `enable_lazy_delta_column_compaction` | true | 延迟合并 delta column |
| `update_compaction_chunk_size_for_row_store` | 0 | row store 的 chunk 大小 |
| `update_compaction_delvec_file_io_amp_ratio` | 2 | delvec 与数据文件的 IO 放大比 |

> 结论：**部分列更新会让 update compaction 变得更"保守"**（提前 break + 保留 delta column），
> 因此垃圾回收比全列更新更慢，`VersionCount` 更容易堆积。这也是为什么需求里把它单列成一个独立话题。

---

# 12. 如果主键表的主键都不相同，compaction 怎么触发？

## 12.1 一句话答案

> **不靠"删除"，靠 size-tiered 的「层内段数 > 1」。**
> 删除（`num_dels`）只影响**优先级**，不影响**能不能触发**。

## 12.2 触发判定：三道相关条件

回到 `get_compaction_score()`（[§10.2 ③](#10-关于-versioncount-停在-345部分覆盖与部分列更新)），逐条看主键全不相同（`num_dels == 0`）时会怎样：

| 闸门 | 代码 | 无删除时 |
|---|---|---|
| 6 | `if (total_inputs == 1 && total_deletes == 0) return -1;` | 只要**不止一个输入**就能过 |
| 7 | 分层后要求存在某层 `candidate.first > 1 \|\| (candidate.first == 1 && candidate.second > 0)` | **`first > 1` 即"该层段数 > 1"** → 能过 |

也就是：**只要同一层里有两个以上 rowset，就会触发**，与有没有删除无关。

## 12.3 分层与选层（真正的触发依据）

```cpp
// tablet_updates.cpp:2963  选层
for (auto& [level, candidates] : candidates_by_level) {
    int64_t total_segments = 0, del_rows = 0, level_score = 0;
    for (auto& e : candidates) {
        level_score += e.score_per_row * (e.num_rows - e.num_dels);
        total_segments += e.num_segments;
        del_rows += e.num_dels;
    }
    if (level_score > max_score && (total_segments > 1 || del_rows > 0)) {   // ★ 关键
        compaction_level = level;
        max_score = level_score;
    }
}
```

`total_segments > 1 || del_rows > 0` 这个条件说明了两件事：

| 场景 | 触发依据 |
|---|---|
| 有删除 | `del_rows > 0`（哪怕该层只有 1 个 rowset） |
| **无删除（主键全不同）** | **`total_segments > 1`**（该层至少 2 个 segment/rowset） |

## 12.4 层是怎么分的：按「有效数据量」

```cpp
// tablet_updates.cpp:3358  _calc_compaction_level
size_t new_rows  = stats->num_rows - stats->num_dels;
size_t new_bytes = stats->byte_size * new_rows / stats->num_rows;   // ← 只算有效数据
// 再按 size_tiered_min_level_size × multiple^level 分层
```

- 主键全不同时 `num_dels = 0` → `new_bytes = byte_size`，就是按 rowset 大小分层
- 我们这批数据每轮约 40KB，20 个 rowset 大小接近 → **都落在同一层** → 该层段数 20 → 必然触发

## 12.5 无删除时合并会发生什么

**输出行数 = 输入行数**（一行不少，因为没有任何行失效）：

```cpp
size_t new_rows = stat.num_rows + e.num_rows - e.num_dels;   // num_dels = 0 时就是累加
```

所以这种 compaction 的收益不是"回收垃圾"，而是：

| 收益 | 说明 |
|---|---|
| **减少 rowset 数** | `VersionCount` 下降 |
| 降低读放大 | 查询要合并的版本变少 |
| 减少元数据 | 每个 rowset 一份 meta |
| 顺便重建更大的 segment | 后续压缩率更好 |

> 对比：有覆盖时 PK 的 compaction 是"**去重 + 回收**"；
> 无覆盖时它就退化成"**整理 + 合并**"，和明细表的 base compaction 效果接近。

## 12.6 级联合并（size-tiered 的经典行为）

选完一层后，合并产出会被重新计算层号，然后**继续往下一层吃**（`do-while`）：

```cpp
compaction_level = _calc_compaction_level(&stat);     // 合并结果落到哪一层
} while (...
    compaction_level_candidate.find(compaction_level) == end() &&   // 该层还没吃过
    candidates_by_level.find(compaction_level) != end() &&
    stat.compaction_score > 0);
```

意味着：小 rowset 合并成中等 → 中等和中等再合并 → 逐级向上，
最终形成一个"大小成层级"的 rowset 集合（这正是 size-tiered 名字的由来）。

受两个上限约束：

| 约束 | 默认 |
|---|---|
| 单次合并输出体积 | `update_compaction_result_bytes × 2` = 2GB |
| 单次输入 rowset 数 | `max_update_compaction_num_singleton_deltas` = 500 |

## 12.7 第二道保险：接近上限时取消 120 秒节流

```cpp
// tablet_updates.cpp:3027
size_t version_count = rowsets.size() - info->inputs.size() + _pending_commits.size();
if (version_count >= config::tablet_max_versions * 80 / 100) {          // ≥ 800
    LOG(INFO) << "tablet:$0 will try to trigger compaction again because of too many compaction version_count:$1";
    // ← 不更新 _last_compaction_time_ms，也就是「不进入 120s 冷却」
} else {
    _last_compaction_time_ms = UnixMillis() + rand() % 10000;           // 正常：进入冷却
}
```

**这是继 [§10.2 ③](#10-关于-versioncount-停在-345部分覆盖与部分列更新) 那个"版本超限例外"之后的第二道保险**：

| 保险 | 触发点 | 作用 |
|---|---|---|
| 第一道（§10.2③） | `version_count > tablet_max_versions` | 突破"待办太多就跳过" |
| **第二道（本节）** | `version_count ≥ 80% × max` | **取消 120s 节流，允许连续压** |

对"主键全不同"的场景很关键：这类写入不会自然减少数据量，
只能靠连续 compaction 把 rowset 数压下去，否则版本数会一直涨到撞 1000。

## 12.8 与明细表的对照

| 维度 | 明细表 | 主键表（主键全不同） |
|---|---|---|
| 触发依据 | 层内 segment 数 ≥ 5 | **层内 segment 数 > 1** |
| 分层依据 | rowset 大小 | rowset 的**有效字节**（此处=大小） |
| 合并输出 | 行数不变 | **行数不变** |
| 效果 | 减少 rowset 数 | 同 |
| 节流 | 无 | 正常 120s；≥80% 上限时取消 |
| 结论 | 两者**行为接近**，只是阈值不同（5 vs 2） |

> 所以"主键全不同"时，主键表的 compaction 退化成了明细表式的"文件整理"，
> 只是阈值更激进（2 个就压），并多了一套"接近上限就连续压"的保护。

## 12.9 怎么验证

```bash
# ① 造一批全是新 key 的数据（改 DataUtils02 的 order_id 起点），灌 20 轮
# ② 观察日志
grep "update compaction start" be.INFO
#   pick:N/valid:M/all:M  —— N 会明显 > 1，且 #rows:输入->相同
grep "apply_compaction_commit finish" be.INFO
#   #row 不为 0（因为有删除才是 0）
grep "will try to trigger compaction again" be.INFO
#   版本数到 80% 时出现

# ③ SQL 侧
SHOW TABLETS FROM db.tbl;       # VersionCount 是否被压下来
SELECT COUNT(*) FROM db.tbl;    # 行数应持续增长（全不同 key）
```

## 12.10 面试问答

**Q1：主键全不相同，update compaction 还会触发吗？**
会。触发依据是"层内段数 > 1"，与删除无关；删除只影响优先级。

**Q2：那它合并后行数会变少吗？**
不会，`输出行数 = 输入行数 - num_dels`，没有删除就不会少。收益是减少 rowset 数、降低读放大。

**Q3：这和明细表的 compaction 有什么区别？**
此时行为很接近（都是"文件整理"），但阈值不同：明细表是层内 ≥5 个，主键表是 >1 个；
另外主键表还会按删除密度排序、有 120s 节流与"80% 上限取消节流"的保护。

**Q4：主键全不同会不会把版本数涨到 1000？**
正常不会。补充机制有两道：版本数超 `tablet_max_versions` 时突破"待办太多"跳过；
达到 80% 上限时取消 120s 节流、允许连续压。

# 那是不是 主键表当主键全不相同时，报too many versions 的概率就大一些？
# compaction score 是怎么计算的？
# 什么时候触发base compaction 和 cumulative compaction ？

---

# 13. 三个延伸问题：too many versions、score 计算、base/cumulative 触发

## 13.1 主键全不相同时，"too many versions" 的概率会更大吗？

**会更大。** 原因不是"更容易坏"，而是**这种场景下 compaction 的"性价比"更低**：

| 维度 | 有覆盖（本次实测） | 主键全不同 |
|---|---|---|
| 数据量 | 恒定 1 万行（覆盖） | **线性增长** |
| 合并输出 | 可能是 **0 行**（全失效） | = 输入行数（必须整份重写） |
| 单次合并代价 | 越压越轻 | **越压越重** |
| 一次能清掉多少 | 一次 `pick:19/valid:20` 清 19 个 | 受体积/数量上限约束 |
| 结果 | 容易收敛到 1~2 | 可能追不上产生速度 |

具体约束（都会让"追不上"更容易发生）：

| 约束 | 默认 | 影响 |
|---|---|---|
| `update_compaction_result_bytes × 2` | 2 GB | 单次合并输出上限，超过就得分几次 |
| `max_update_compaction_num_singleton_deltas` | 500 | 单次最多吃 500 个 rowset |
| `update_compaction_per_tablet_min_interval_seconds` | 120s | 每 tablet 两分钟才一次 |
| `update_compaction_num_threads_per_disk` | 1 | 每盘串行 |

**所以判断依据要区分**：

| 场景 | `VersionCount` 的命运 |
|---|---|
| 有覆盖（本次） | 导入中涨到 18~20，导入停 2 分钟后掉到 1~2 |
| 全不同 key | 只要导入速率 > 合并速率，就会持续上涨；靠 80% 上限的"连续压"兜底 |

**缓解手段**（按有效性排序）：

1. **加大单批数据量**（把 20 × 1 万改成 2 × 10 万）——直接从源头减少 rowset 产生；
2. 降低导入频率 / 错峰；
3. 提高 `update_compaction_num_threads_per_disk`、`max_compaction_concurrency`；
4. 调大 `update_compaction_result_bytes`（让单次能合并更多）。

> 注意：这道保险只在"版本数 ≥ 80% 上限"时才取消节流，
> 也就是说**系统会先让你涨到 800 才开始拼命压**——所以别指望它完全兜住高频写入。

## 13.2 compaction score 是怎么计算的（主键表）

主键表有**两个层级**的 score，别混：

| 层级 | 函数 | 作用 |
|---|---|---|
| **rowset 级** | `_calc_compaction_score(RowsetStats*)` | 决定"哪些 rowset 值得压、谁先压" |
| **tablet 级** | `get_compaction_score()` 的返回值 | 决定"这个 tablet 的优先级"，给调度器排序 |

### 13.2.1 rowset 级：源码里的公式

```cpp
// tablet_updates.cpp:3382
void TabletUpdates::_calc_compaction_score(RowsetStats* stats) {
    if (stats->num_rows == 0) {
        stats->compaction_score = config::update_compaction_size_threshold;   // 空 rowset：直接给最高基础分
        return;
    }
    const int64_t cost_record_write = 1;
    const int64_t cost_record_read  = 4;
    auto delete_bytes = (int64_t)(stats->byte_size * (double)stats->num_dels / stats->num_rows);

    stats->compaction_score =
          config::update_compaction_size_threshold * (stats->num_segments > 1 ? stats->num_segments - 1 : 1)
        + (cost_record_read + cost_record_write) * delete_bytes     // 删除越多，分数越高
        - cost_record_write * stats->byte_size;                     // 不删的话只写一次，减掉
}
```

翻译成人话（`threshold = 256MB`）：

```
score ≈ 256MB × (segment 数 - 1) + 5 × 被删除的字节 - 数据总字节
```

三个结论：

| 结论 | 解释 |
|---|---|
| **segment 数是绝对主导** | 每多 1 个 segment 就多 256MB 分，删除项只有 5×字节的量级 |
| 删除会提分但幅度小 | 40KB 的 rowset 全删也只多 ~200KB 分（相对 256MB 是 0.08%） |
| 单 segment 且无删除仍有正分 | `(num_segments>1 ? n-1 : 1)` → 给 1，即 `256MB - byte_size`，仍然 > 0 → 仍是候选 |

### 13.2.2 排序用的 per-row 分

选谁先压，用的是"每有效行分摊多少分"：

```cpp
e.score_per_row = (float)((double)stat.compaction_score / (stat.num_rows - stat.num_dels));
```

- 分母是**有效行数**，不是总行数
- 分数越高 = 每个有效行摊到的"垃圾/碎片"越多 = 越该先压

### 13.2.3 tablet 级：给调度器的优先级

```cpp
// 累加所有候选 rowset 的 score，再按 threshold/10 缩放
total_score += itr->second->compaction_score;
...
return total_score / std::max(1L, config::update_compaction_size_threshold / 10);   // 除以 25.6MB
```

举例：20 个 40KB 的 rowset，每个约 256MB 分 → 合计约 5.1GB → 返回值 ≈ **200**。

### 13.2.4 和明细表 score 的区别

| | 明细表（size-tiered） | 主键表 |
|---|---|---|
| score 组成 | `segment_num + 数据量加成 + level_bonus`，再归一化 | `256MB × (segments-1) + 5×删除字节 - 数据字节` |
| 准入依据 | 层内 `segment_num ≥ 5` | 层内 `segments > 1` 或 `del_rows > 0` |
| 排序 | 层 score 高者优先 | 每有效行的 score 高者优先 |

**共同点**：两者都不是"按行数"，而是**按 segment 数与删除/碎片程度**。

## 13.3 base compaction 和 cumulative compaction 什么时候触发？

### 13.3.1 先说结论：主键表**不参与**这两类

```cpp
// tablet_manager.cpp:656  采集 base/cumulative 候选
if (tablet_ptr->keys_type() == PRIMARY_KEYS) {
    continue;                    // ← 主键表直接跳过
}
```

所以下面说的都是**明细表 / 聚合表 / 唯一表**（以及任何非 PK 的本地表）。

### 13.3.2 默认策略（size-tiered 开启）：一套 picker，按"是否含 version 0"分流

```
某层 segment_num ≥ 5 且 score 最高
    ├─ 该层首行 start_version == 0  → BASE_COMPACTION
    └─ 否则                          → CUMULATIVE_COMPACTION
```

| 类型 | 触发条件 |
|---|---|
| **base** | ① 选中层包含 version 0；② 距上次 base 超 24h（`base_compaction_interval_seconds_since_last_operation=86400`）；③ delete 谓词数 ≥ `tablet_max_versions/10`（100）；④ 手动 `ALTER TABLE ... BASE COMPACT` |
| **cumulative** | 选中层不含 version 0，且层内 segment_num ≥ `min(5, level_multiple)` |

调度节奏：

| 配置 | 默认 |
|---|---|
| `cumulative_compaction_check_interval_seconds` | 1s |
| `base_compaction_check_interval_seconds` | 60s |
| `enable_event_based_compaction_framework` | true（导入后触发一轮，实测两波间隔 30s） |

### 13.3.3 传统策略（`enable_size_tiered_compaction_strategy=false`）：分别判定

| 类型 | 触发条件 |
|---|---|
| cumulative | `score ≥ min_cumulative_compaction_num_singleton_deltas`（5），**或** 候选首行 `start_version == cumulative_layer_point` |
| base | 候选 > 1 且不是「[0-1] 空 + [2-y]」特例 |
| 两者都满足 | 比 score，大者胜 |

### 13.3.4 一张总表

| 表模型 | base/cumulative | update compaction |
|---|---|---|
| 明细表 / 聚合表 / 唯一表 | ✅ 触发（见上） | ❌ |
| **主键表** | ❌ **不参与**（代码直接跳过） | ✅ 唯一类型 |

## 13.4 面试速答

**Q1：主键全不同，会更容易报 too many versions 吗？**
会。数据量线性增长、每次合并必须整份重写（输出行数 = 输入行数），
加上 2GB / 500 个 / 120s 三重限制，更容易追不上；靠"80% 上限取消节流"兜底。

**Q2：主键表的 compaction score 怎么算？**
rowset 级：`256MB × (segment 数 - 1) + 5 × 删除字节 - 数据字节`；
选谁先压用 `score / 有效行数`；tablet 级把所有候选分加起来除以 25.6MB 作为调度优先级。

**Q3：base 和 cumulative 什么时候触发？**
明细表（默认 size-tiered）：选中层含 version 0 → base，否则 cumulative；
层内 segment 数 ≥ 5 才够资格；另有 24h 未做 base、delete 谓词过多等强制 base 的条件。

**Q4：主键表有 base/cumulative 吗？**
没有。`tablet_manager.cpp:656` 直接把主键表从 base/cumulative 的候选里剔除，
主键表只走 update compaction。
