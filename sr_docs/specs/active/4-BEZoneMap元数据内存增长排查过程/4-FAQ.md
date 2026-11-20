# 4 · 社区修复 PR 分析：ZoneMap 元数据内存问题怎么修的

> 结论先行：**社区有过一条直击要害的修复（#77893），但现场版本比它早了 9 个月，没赶上。**
> 本文用本地 git 历史逐条核对，区分"现场缺什么"与"当前分支已有什么"。

---

## 0. 一图看清修复谱系

```
2023-08  #28515  写侧：zonemap 按需分配 + 全 null 不写 64K         ← 3.3.6 已含
2023-08  #28370  读侧：全 null 的 zonemap 加载内存优化             ← 3.3.6 已含（release_min/max）
2023-10  #31978  计费：索引懒加载后要更新 segment 计费             ← 3.3.6 已含（backport 3.1/3.2）
2024-03  #49169  特性：本地表引入 metadata LRU 缓存                ← 3.3.6 已含
2024-04  #50040  修补：缓存上限溢出 / 优雅退出                     ← 3.3.6 已含
2024-06  #51494  修补：查询时把条目移到 LRU 最新                   ← 3.3.6 已含
2026-04  #71459  死锁：share-nothing 下 warmup 死锁                ← 3.5/4.0/4.1，3.3 未含
2026-09  #77893  主修复：懒加载后刷新 rowset 的 cache charge       ← ★ 现场缺的就是这个
```

**现场 build `c63401a` 停在 2025-12-12，正好落在 #51494 之后、#77893 之前。**

---

## 1. 现场版本到底缺什么（git 实证）

```bash
$ git log -1 --format='%ad %s' --date=short c63401a
2025-12-12 [DSR-BugFix-291] AuthChecker disable rule of ...
```

在 `c63401a` 上取 `segment.cpp`：

```cpp
void Segment::update_cache_size() {
    if (_tablet_manager != nullptr) {                 // 只有存算分离（lake）分支
        _tablet_manager->update_segment_cache_size(file_name(), ...);
    }
    // ← 本地表：什么都没有
}
```

同时确认：

| 在 c63401a 上检查 | 结果 |
|---|---|
| `metadata_cache.h` 有 `update_rowset_charge` 吗 | **没有** |
| `segment.h` 有 `_lazy_mem_update` 吗 | **没有** |
| `rowset.h` 有 `should_update_charge` / `consume_lazy_mem_update` 吗 | **没有** |
| `metadata_cache.cpp` 有 `cache_rowset` 吗 | **有**（`_insert(key, ptr, ptr->segment_memory_usage())`） |

**这就锁定了根因**：本地 LRU 存在，但计费**只在插入那一刻算一次**；
之后无论加载多少 ZoneMap，`update_cache_size()` 对本地表都是空操作 → **计费永久冻结**。

```
LRU 计费 = Rowset::do_load() 时的 segment_memory_usage()（此时索引尚未加载，很小）
实际占用 = 该值 + 后续加载的全部 page ZoneMap（可以到 122G）
```

现场 `LRU 4.04 GiB` vs `column_zonemap_index 122G` 的 30 倍差距，就是这么来的。

---

## 2. 主修复 #77893：`Refresh rowset metadata cache charges after lazy loading`

> PR: [StarRocks#77893](https://github.com/StarRocks/starrocks/pull/77893)
> 本地回灌提交：`961bfe397f`（2026-09-08）
> 事故时间：2026-09-11（**修复落地 3 天后**，但集群是 2025-12 的包）

### 2.1 改了三处

**① 给 Segment 加"脏标记"**（`segment.cpp` / `segment.h`）

```cpp
void Segment::update_cache_size() {
    if (_tablet_manager != nullptr) {
        _tablet_manager->update_segment_cache_size(file_name(), ...);
    } else {
        // Local rowsets refresh their charge when the last reader releases.
        _lazy_mem_update.store(true, std::memory_order_release);   // ★ 只打标记
    }
}
```

**② 在"最后一个 reader 释放"时刷新计费**（`rowset.h`）

```cpp
if (_refs_by_reader == 0) {
    ...
    bool has_lazy_mem_update = false;
    for (const auto& segment : _segments) {
        has_lazy_mem_update |= segment->consume_lazy_mem_update();
    }
    if (has_lazy_mem_update) {
        // 先消费脏标记再快照，保证并发更新在下一轮仍然有效
        metadata_cache_charge = segment_memory_usage();
        should_update_charge = true;
    }
}
// 关键注释：Compute the charge under |_lock|, but update MetadataCache after releasing it,
//           because updating the charge may evict this rowset and call Rowset::close().
if (should_update_charge) {
    _update_metadata_cache_charge(metadata_cache_charge);   // ★ 解锁之后再改缓存
}
```

**③ 给 LRU 增加"带 owner 校验的更新"**（`metadata_cache.*` + `lru_cache.*`）

```cpp
void MetadataCache::update_rowset_charge(Rowset* ptr, size_t charge) {
    // 比较 weak_ptr 的 owner，确保更新的是同一个 Rowset
    auto rowset_owner_matches = [](void* value, const void* ctx) { ... };
    _cache->update_charge_if(CacheKey(key), charge, rowset_owner_matches, &expected);
}
```

**为什么要 owner 校验**：如果直接"重新 insert"来更新大小，
`_insert` 会触发旧条目的 deleter → `Rowset::close()` → 可能**错误关闭仍在使用的同一个 Rowset**
（`_cache_value_deleter` 里就是 `rowset->close()`）。

### 2.2 修复的设计取舍（很重要）

修复后的注释明确写了它**不是实时**的：

```text
The snapshot and cache update are intentionally not atomic.
Concurrent reader cycles may apply charge updates out of order,
so the cached charge is best-effort and may remain stale until another update.
This affects cache eviction decisions only and is not used for object lifetime
or query/data correctness.
```

翻成人话：

| 取舍 | 说明 |
|---|---|
| **为什么不在加载时立即更新** | 加载发生在持有 Rowset 锁的路径里；更新 charge 可能触发淘汰 → `close()` → 再抢同一把锁 → **死锁** |
| 所以选择 | 先记脏标记，等"最后一个 reader 释放"这个安全时刻再更新 |
| 代价 | **最终一致**：热点 rowset 长期有 reader 时，计费仍可能滞后一段时间 |
| 边界 | 只影响淘汰决策，不影响数据正确性 |

### 2.3 它修好了什么、没修好什么

| 项 | 修复前（c63401a） | 修复后（#77893） |
|---|---|---|
| 本地表 charge 更新 | **从不更新** | 末读者释放时更新 |
| LRU 能否感知索引增长 | ❌ 永远看不到 | ✅ 能看到（可能滞后） |
| 淘汰是否会被触发 | ❌ 永不触发 | ✅ 可以触发 |
| 锁安全 | insert 路径有风险 | 更新放在解锁之后 |
| 实时性 | — | ⚠️ 最终一致 |

**结论**：这条 PR 正好补上了"计费冻结"这个洞，是本次事故最直接对应的修复。

---

## 3. 前置 PR #31978：为什么会先有"计费不准"

> PR: [StarRocks#31978](https://github.com/StarRocks/starrocks/pull/31978)（2023-10，backport 3.1/3.2）

PR 描述原文：

> When loading a segment, only the footer and column meta are loaded, and indexes are loaded lazily when they are used.
> So segment memory usage is inaccurate when the segment is loading and inserted into the metadata cache.
> Therefore, the segment memory usage needs to be updated when the indexes are loading.

它做的是"索引加载后更新 segment 计费"，
但**只对 lake（存算分离）路径生效**——本地表那条 else 分支一直是空的，
所以才有了 2026 年的 #77893 来补本地表。

---

## 4. 体积侧的两个优化：让"每个对象"变小

### 4.1 #28515：按需分配 + 全 NULL 不写 64K

> PR: [StarRocks#28515](https://github.com/StarRocks/starrocks/pull/28515)（2023-08，作者 trueeyu）

PR 描述：

> Currently: For varchar(65536), min_zone_map will alloc 64K mem first.
> If the value is all null, will write 64K size zonemap to segment file.
> After: 1. Allocate memory on demand for zonemap. 2. If the value is all null in page,
> no need to write 64K min zonemap to segment file.

效果（PR 里的例子）：单 segment 文件 **131K → 0.6K**。

这正是源码里那段注释对应的历史坑：

```cpp
// zone_map_index.cpp:328
// if the column type is varchar(length) and the values is all null,
// a zonemap string of length will be written to the segment file,
// causing the loaded metadata to occupy a large amount of memory.
```

### 4.2 #28370：读侧内存优化

> PR: [StarRocks#28370](https://github.com/StarRocks/starrocks/pull/28370)（回灌 #28451 / #28452）

就是我们 3.3.6 里看到的 `release_min()` / `release_max()` 逻辑：
加载时若发现"整页全 NULL"，直接释放 min/max，避免旧文件继续占内存。

### 4.3 这两条对本次事故的意义

它们降低的是**单对象体积与总量**，不是"计费"问题：

| 措施 | 作用 | 对 122G 的效果 |
|---|---|---|
| #28515 | 不再写 64K 的假 min | 新数据不会再有巨型对象 |
| #28370 | 旧数据加载时释放 | 存量也能省一部分 |
| **但不改** | 计费仍然冻结 | **不解决"不淘汰"** |

所以体积优化是"少涨一点"，#77893 才是"涨了能淘汰"。

---

## 5. 缓存机制本身的修补链

| PR | 内容 | 本地提交 |
|---|---|---|
| #49169 | 本地表引入 metadata LRU（`cache_rowset`） | `2bf72d8e96` |
| #50040 | 修缓存上限溢出 / 优雅退出 | `5c9703beec` |
| #51494 | 查询时把条目移到 LRU 最新（warmup/touch） | `bc7864deb4` |

值得注意的是 **#51494 已经把 warmup 改成了 `touch`**：

```cpp
void MetadataCache::_warmup(const std::string& key) {
    // load() holds the Rowset lock. Touch must not evict and re-enter close().
    _cache->touch(CacheKey(key));
}
```

注释直接点出了"持有 Rowset 锁时不能触发淘汰"这个约束——这也是 #77893 把计费更新放到解锁之后的原因。

---

## 6. 死锁修复 #71459：为什么 3.3 没有、需不需要担心

> PR: [StarRocks#71459](https://github.com/StarRocks/starrocks/pull/71459)（2026-04，srlch）

PR 给出的现场栈：

```text
Rowset::load()
  → MetadataCache::refresh_rowset()
  → ShardedLRUCache::release()
  → MetadataCache::_cache_value_deleter()
  → Rowset::close()          ← 又要拿同一把锁
  → __lll_lock_wait（卡死）
```

修法：**"Use touch instead of lookup + release to refresh the cache to avoid the deconstruction"**
（用 touch 而不是 lookup+release，避免触发析构）。

| 问题 | 3.3.6（本仓库 HEAD）状态 |
|---|---|
| warmup 路径 | ✅ 已是 `touch`（#51494） |
| 计费更新路径 | ✅ 在解锁之后（#77893） |
| `cache_rowset` 的 insert 路径 | ⚠️ 仍可能"插入即淘汰"→ deleter → close |
| #71459 本身 | ❌ 未回灌 3.3（只到 3.5/4.0/4.1） |

所以现场**是否真的死锁过**仍需证据；但"不能在持锁时触发淘汰"这条约束，3.3.6 已经通过 touch + 解锁后更新基本规避了。

---

## 7. 另外两条相邻修复（参考）

| PR | 内容 | 与本事故关系 |
|---|---|---|
| [StarRocks#46067](https://github.com/StarRocks/starrocks/pull/46067) | 主键表 compaction 后释放元数据内存 | 解释"为什么 PK 表不进 LRU 但占 Tracker" |
| [StarRocks#82463](https://github.com/StarRocks/starrocks/pull/82463) | 稳定 lake 元数据的内存记账 | 存算分离场景的同类问题 |

社区论坛里还有一组**运维侧**的经验（[column_metadata 内存居高不下](https://forum.mirrorship.ai/t/topic/12229)），维护者给的缓解手段是：

- `data_page_size=1048576`（**页变大 → 页数变少 → page ZoneMap 对象变少**）
- 减少 tablet / bucket 数量
- 调小 `inc_rowset_expired_sec`、`tablet_rowset_stale_sweep_time_sec`（让 stale rowset 更快释放）
- PK 表关闭 `enable_pk_value_column_zonemap`

这些和源码修复是**两个层面**：代码修"计费与淘汰"，配置修"总量"。

---

## 8. 对本次事故的最终判定

| 判定 | 依据 |
|---|---|
| **直接原因** | 本地表 LRU 计费冻结 → 容量 47.4G 从未被感知 → 淘汰从不触发 |
| **为什么会冻结** | 现场 build `c63401a` 缺 #77893（`update_cache_size()` 本地分支为空） |
| **为什么涨这么多** | page ZoneMap 按"整段整列"加载 + 可能的长字符串/全 NULL 放大 |
| **为什么关开关没根治** | runtime filter 路径不受 `enable_index_page_level_zonemap_filter` 控制 |
| **升级能否解决** | 升到含 #77893 的版本可让"淘汰生效"；但**最终一致**，且 #71459（死锁）未在 3.3 |

---

## 9. 如果要在 3.3 上自己修，最小补丁思路

按 #77893 的形态回移三处即可：

| # | 改动 | 风险 |
|---|---|---|
| 1 | `Segment::update_cache_size()` 本地分支置 `_lazy_mem_update` | 低 |
| 2 | `Rowset` 在 `_refs_by_reader == 0` 时消费标记并快照 `segment_memory_usage()` | 中（要确认释放路径） |
| 3 | 解锁后再 `update_rowset_charge`，并给 LRU 加 `update_charge_if`（owner 校验） | 中（要改 lru_cache） |
| 4（可选） | 给 runtime filter 路径也加 `enable_index_page_level_zonemap_filter` 判断 | 低 |

**验证方法**：

```sql
-- 观察两个指标的比值是否收敛
--   metadata_cache_bytes_total（LRU 计费）
--   column_zonemap_index_mem_bytes（真实占用）
-- 修复后：加载 ZoneMap 并等查询结束后，两者差距应显著缩小
```

---

## 10. 复盘问答

**Q1：社区到底是怎么修这个问题的？**
核心一条：**#77893**——索引懒加载之后，要在"最后一个 reader 释放"时刷新 rowset 在 LRU 里的计费，
并且要**解锁之后**再去改缓存（否则可能触发淘汰→close→死锁）。

**Q2：现场版本为什么没生效？**
事故 build `c63401a` 是 2025-12 的，`Segment::update_cache_size()` 的本地分支是空的；
#77893 在 2026-09-08 才合入（事故前 3 天），集群没这个代码。

**Q3：修复后是不是就实时了？**
不是。修复注释明确说是 **best-effort**：快照与更新非原子，可能滞后一轮。
它只保证"最终能反映"，不保证"随时准确"。

**Q4：为什么不在加载 ZoneMap 的时候就更新计费？**
因为加载路径持有 Rowset 锁，更新计费可能触发淘汰 → `Rowset::close()` → 再抢同一把锁 → 死锁。
#71459 的现场栈就是这个形态。

**Q5：体积优化（#28515/#28370）和这个修复是什么关系？**
前者让"每个对象更小"，后者让"涨了能淘汰"。两者互补，缺一不可：
只有体积优化，遇到大量页仍会涨；只有计费修复，涨的速度还是快。

**Q6：升级到新版本还需要做什么？**
① 确认版本包含 #77893（以及 3.5+ 的 #71459）；
② 仍需处理 runtime filter 的开关盲区；
③ 用 `data_page_size`、桶数、tablet 数控制总量；
④ 监控 `metadata_cache_bytes_total` 与 `column_zonemap_index` 的比值。

**Q7：这次事件最值得写进复盘的一句话是什么？**
> **缓存的"容量"不是问题，"计费"才是问题。**
> 一个永远只记 4G 的账本，配 47G 的预算，等于没有预算。

# 补充了出问题的SR表信息有用吗
- sr_docs/specs/active/4-BEZoneMap元数据内存增长排查过程/5-demo_perf_monitor_agg.sql
---

# 11. 补了出问题的表 DDL 有用吗？—— 非常有用，能定位到结构

> 表：`demo_perf_monitor_agg`（见 `5-demo_perf_monitor_agg.sql`）
> 用途：把"内存为什么涨"从**机制推断**推进到**结构性定位**。

## 11.1 一眼看出的三个高危结构

| # | 结构 | 数值 | 命中内存公式的哪一项 |
|---|---|---|---|
| A | **7 个 `varchar(65533)` 列，且全是 key 列** | 7/16 列 | **每个对象的大小**（min/max 字符串长度） |
| B | **`DISTRIBUTED BY HASH(__time)`，而 `__time` 是分区列** | 分区内常量 | **对象的数量**（页数爆炸） |
| C | **92 个日分区**（`start=-90`） | 92 | **被触达的 segment 数** |

三者相乘，正好是根因分析里的那个公式：

```
内存 ≈ Σ(被触达的列页数) × 每对象字节
      ≈ 分区数 × 段数 × 列数 × 每列页数 × 每页 min/max 长度
```

## 11.2 A：7 个 65533 的 varchar 全是 key 列 —— 最危险的一条

```sql
`namespace` varchar(65533) NULL DEFAULT "N/A",
`subtag`    varchar(65533) NULL DEFAULT "N/A",
`extra3`    varchar(65533) NULL DEFAULT "N/A",
`extra2`    varchar(65533) NULL DEFAULT "N/A",
`extra1`    varchar(65533) NULL DEFAULT "N/A",
`bizDef`    varchar(65533) NULL DEFAULT "N/A",
`jvmInfo`   varchar(65533) NULL DEFAULT "N/A",
...
AGGREGATE KEY(`__time`, `namespace`, `subtag`, `extra3`, `extra2`, `extra1`, `bizDef`, `jvmInfo`)
```

**为什么危险**：

| 事实 | 后果 |
|---|---|
| 它们是 **key 列** | 会被谓词触达（`=`/`in`/范围），从而**触发 page ZoneMap 加载** |
| 类型是 **varchar(65533)** | 单页 min/max 字符串**可以很长**（尤其 `jvmInfo` 像 JSON） |
| 有 **7 个** | 一条查询带 3~5 个这类条件，就同时加载 3~5 列的索引 |

对照源码注释里的坑（`zone_map_index.cpp:328`）：`varchar(N)` 全 NULL 页在旧版本会写入长度约 N 的串。
**这里的 N = 65533，是最大档位。**

## 11.3 B：`HASH(__time)` + `__time` 是分区列 —— 数据全挤在一个桶

```sql
PARTITION BY RANGE(`__time`) ...
DISTRIBUTED BY HASH(`__time`)
```

**分区内 `__time` 是常量**（一天一个分区，分区键就是 `__time` 的日期部分），
所以同一分区内所有行的 `__time` 值**完全相同** → 哈希到**同一个 bucket**。

后果：

| 项 | 影响 |
|---|---|
| 单 tablet 行数 | 一个分区的数据**全落在一个 tablet** |
| 页数 | 行数越多 → 页数越多 → **ZoneMap 对象数线性上升** |
| 副本放大 | ×3 副本，每台 BE 各一份 |
| 分桶失效 | 应该分散的写入/查询压力集中在单点 |

这是**"为什么单表能贡献巨量 ZoneMap"最关键的一条**：
分桶本来应该把"页数"摊到 10 个 tablet 上，这里等于只有 1 个。

> 顺带：这也是典型的"分桶列选错"案例——把分区列当分桶列，
> 等价于没有分桶。（与明细表实验里 `HASH(dt, city_id)` 是同一类错误。）

## 11.4 C：92 个日分区 —— 全表扫描就是 92 倍

```sql
"dynamic_partition.start" = "-90",
"dynamic_partition.end" = "1",
```

| 场景 | 触达的段 |
|---|---|
| 查今天 | 1 个分区 |
| 查最近 7 天 | 7 个分区 |
| **不带时间条件 / 时间范围很宽** | **92 个分区** |

而每条被谓词命中的列，在每个 segment 上都会**整段加载**它的全部 page ZoneMap。

## 11.5 一个附带的发现：前缀索引在这里几乎失效

`AGGREGATE KEY` 的顺序是：

```
__time, namespace, subtag, extra3, extra2, extra1, bizDef, jvmInfo
```

短键索引规则（`FeConstants`）：最多 3 列、最多 36 字节，且 **VARCHAR 只能有一个且必须在最后**。

这里第 2 列就是 varchar → 短键索引**只能覆盖 `__time` 一列**。
于是对 `namespace/subtag/extra*/bizDef` 的过滤，**主要只能靠 ZoneMap**：

> 前缀索引越弱 → 越依赖 ZoneMap → **越容易触发大量 page ZoneMap 加载**。
> 这是一个"表设计 → 索引能力 → 内存放大"的完整传导链。

## 11.6 量级估算（敏感性分析）

假设：单分区 100 万行全在一个 tablet，页面 64KB，7 个 varchar 列全部被谓词触达。

| varchar 平均长度 | 单列页数 | 单页 min/max | 单 segment 索引 | 92 分区 × 2 段 |
|---|---|---|---|---|
| 20 B（短标签） | ~310 | ~90 B | ~0.2 MB | **~37 MB** |
| 200 B | ~3,100 | ~450 B | ~9.8 MB | **~1.8 GB** |
| **2 KB（JSON 类）** | ~31,000 | ~4 KB | **~868 MB** | **~160 GB** |

**结论**：只要 `jvmInfo`/`extra*` 这类列的实际值到 KB 级，
**单表就能贡献上百 GB 量级**——与现场 `column_zonemap_index 122G` 完全吻合。

> 注意：这是"敏感性估算"，不是实测。真正的数字取决于
> **实际 min/max 长度**与**每分区行数**，这正是下面还要补的两项证据。

## 11.7 由这张表直接推出的缓解措施（比通用建议更具体）

| 优先级 | 动作 | 针对哪一条 | 预期效果 |
|---|---|---|---|
| **P0** | **改分桶列**：`DISTRIBUTED BY HASH(namespace, subtag)` 之类 | 根因 B | 页数摊到多个 tablet，单表占用 ÷10 |
| **P0** | 把 `jvmInfo` / `extra*` 移出 key 列（改成 value 列 + `REPLACE`/`MAX`） | 根因 A | 谓词不再触达它们 → **不再加载这几列的 ZoneMap** |
| P1 | 收窄类型：`varchar(65533)` → 实际长度（如 512/1024） | 根因 A | 单对象变小；也影响落盘 |
| P1 | 调大 `data_page_size`（如 1MB） | 页数 | **页数 ↓ → 对象数 ↓**（社区维护者也给过这条建议） |
| P2 | 限制查询时间范围（分区裁剪） | 根因 C | 92 → 7 天，少一个数量级 |
| P2 | 对这张表关闭 page ZoneMap 过滤（全局开关代价大，建议单表维度评估） | 止损 | 不再新增加载 |

**最有效的两条**是 P0：**分桶列选错**与**把大字段放进 key**——
前者放大"数量"，后者放大"单个大小"，正好对应公式的两端。

## 11.8 还需要补的两项证据（据此可把估算变成实测）

| # | 缺什么 | 怎么拿 |
|---|---|---|
| 1 | **每分区行数 / 每 tablet 页数** | `SHOW TABLETS` 的 RowCount；或 `information_schema.be_tablets` 的 `NUM_SEGMENT` / `DATA_SIZE` |
| 2 | **7 个 varchar 列的实际 min/max 长度** | `SELECT MAX(LENGTH(jvmInfo)), AVG(LENGTH(jvmInfo)) ...` 抽样；或解析 segment footer |

拿到这两项，11.6 的敏感性表就能落成一个确定数字，直接写进事故报告。

## 11.9 结论

| 问题 | 回答 |
|---|---|
| 补这张表 DDL 有用吗？ | **非常有用**：定位到了"7 个 65533 varchar 作 key + 分区列当分桶列 + 92 分区"三个放大器 |
| 它解释了 122G 吗？ | **能解释量级**（敏感性估算上限 ~160GB），但需实际长度确认 |
| 它改变了根因判断吗？ | 不改变机制（计费冻结仍是"不淘汰"的原因），但**补上了"为什么单表这么大"** |
| 最有价值的行动项 | **改分桶列** + **把大 varchar 移出 key** |
