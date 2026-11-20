# 10 · persistent index（持久化主键索引）

> 依据：SR 3.3.6 源码（`PropertyAnalyzer` / `OlapTableFactory` / `persistent_index.cpp`）
> + 本次实测日志（原始日志已移出归档）。
>
> 一句话：**它是「主键索引」的磁盘形态；不开它，主键索引就全在内存里。**

---

## 1. persistent index 是什么？

### 1.1 先明确它持久化的是什么

主键表有一份**主键索引**：`key（前缀编码）→ (rssid, rowid)`，用来：

- 判断 key 是否已存在
- 找到旧版本位置以打删除标记
- 点查时直接定位

而 `persistent index` 就是把**这份索引从"纯内存"变成"内存 + 磁盘分层"**。

### 1.2 三级结构

```
L0：内存缓冲（写满落盘）        l0_min_mem_usage = 2MB  → l0_max_mem_usage = 100MB
   ↓ flush（单文件上限 200MB）
L1：磁盘临时文件（多个）        l0_max_file_size = 200MB
   ↓ merge（数量到阈值）
L2：持久化主数据（文件数上限）   max_allow_pindex_l2_num = 5
```

| 配置 | 默认 | 含义 |
|---|---|---|
| `l0_min_mem_usage` | 2 MB | L0 起步内存 |
| `l0_max_mem_usage` | **100 MB** | 单 tablet 的 L0 上限，超过就 flush 到 L1 |
| `l0_max_file_size` | 200 MB | 单个 L1 文件上限 |
| `l0_l1_merge_ratio` | 10 | L1 合并触发比例 |
| `max_tmp_l1_num` | 10 | 临时 L1 文件数上限 |
| `max_allow_pindex_l2_num` | 5 | L2 文件数上限 |
| `pindex_major_compaction_num_threads` | 0（自动） | L2 主合并线程数 |
| `pindex_major_compaction_limit_per_disk` | 1 | 每盘同时只做 1 个 |
| `pindex_major_compaction_schedule_interval_seconds` | 15 | 调度间隔 |

### 1.3 日志形态

```text
persistent_index.cpp:5165] load persistent index tablet:10031 version:19.1
  size: 0 l0_size: 7 l0_capacity:11 #shard: 0 l1_size:0 l2_size:0 memory: 379 status: OK time:0ms
```

| 字段 | 含义 |
|---|---|
| `l0_size / l0_capacity` | 内存里的条目数 / 容量 |
| `l1_size / l2_size` | 磁盘上的 L1 / L2 文件数 |
| `memory` | 索引占用的内存字节 |

---

## 2. 只有主键表才有这个属性吗？

### 2.1 功能上：**是**，因为只有主键表有主键索引

| 表模型 | 有主键索引吗 | persistent index 有意义吗 |
|---|---|---|
| 明细表（DUP） | ❌ | 写了也**没有任何效果** |
| 聚合表（AGG） | ❌ | 同上 |
| 唯一表（UNIQUE） | ❌ | 同上 |
| **主键表（PK）** | ✅ | ✅ |

### 2.2 但属性本身**不做表模型校验**

```java
// PropertyAnalyzer.java:884
public static Pair<Boolean, Boolean> analyzeEnablePersistentIndex(Map<String, String> properties, boolean isPrimaryKey) {
    if (properties != null && properties.containsKey(PROPERTIES_ENABLE_PERSISTENT_INDEX)) {
        String val = properties.get(PROPERTIES_ENABLE_PERSISTENT_INDEX);
        properties.remove(PROPERTIES_ENABLE_PERSISTENT_INDEX);
        return Pair.create(Boolean.parseBoolean(val), true);      // ← 显式写了就照单全收
    } else {
        if (isPrimaryKey) {
            return Pair.create(Config.enable_persistent_index_by_default, false);   // PK 默认 true
        }
        return Pair.create(false, false);                          // 非 PK 默认 false
    }
}
```

结论：

| 情况 | 行为 |
|---|---|
| PK 表不写这个属性 | 默认 **true**（`enable_persistent_index_by_default = true`） |
| PK 表显式写 | 按写的值 |
| **非 PK 表显式写 `true`** | **建表能成功**，但没有主键索引可持久化 → **实际无效** |
| 非 PK 表不写 | false |

> 所以严格说：**属性不是 PK 专属，但"效果"是 PK 专属**。
> 在明细表上写 `"enable_persistent_index" = "true"` 只是元数据里多一个值，不会产生任何索引文件。

### 2.3 云原生表还多一层选择

只有**存算分离（cloud native）表**才解析 `persistent_index_type`：

```java
// PropertyAnalyzer.java:1335
if ("LOCAL".equalsIgnoreCase(type))         return TPersistentIndexType.LOCAL;
if ("CLOUD_NATIVE".equalsIgnoreCase(type))  return TPersistentIndexType.CLOUD_NATIVE;
// 未指定时由 enable_cloud_native_persistent_index_by_default 决定
```

| 类型 | 索引存哪 |
|---|---|
| `LOCAL` | 本地磁盘（需要 CN 配置了 storage_path） |
| `CLOUD_NATIVE` | 对象存储 |

本地表（我们的场景）不涉及这个选项。

### 2.4 一个重要限制：本地表**不能 ALTER** 这个属性

```java
// SchemaChangeHandler.java:2081
throw new DdlException("only support alter enable_persistent_index in shared_data mode");
```

意味着**本地主键表如果建表时选错了，只能重建表**。所以建表时就要定好。

---

## 3. 设为 true，能解决什么问题？

### 3.1 四个收益

| # | 问题 | 不开 persistent index 时 | 开了之后 |
|---|---|---|---|
| 1 | **重启/加载慢** | 要从所有 rowset 重建主键索引，单 tablet 千万行时可能数分钟到数十分钟 | 直接从 L2 加载，日志里 `load persistent index ... time:0ms` |
| 2 | **内存占用高** | 索引与行数成正比，全在内存 | 内存只留 L0（≤100MB/tablet），其余在磁盘 |
| 3 | **单 tablet 容量受限** | 索引撑爆内存 → tablet 不能太大 | 索引不再受内存约束，可以做大 tablet |
| 4 | 云原生场景 | 只能用本地盘 | 可选 `CLOUD_NATIVE` 存对象存储 |

**第 1 条是最容易被低估的**：主键表重启时重建索引要扫描全部 rowset 的 key，
数据量一大就是"重启即长尾"；持久化后变成一次文件加载。

### 3.2 代价（没有免费的午餐）

| 代价 | 说明 |
|---|---|
| **写入多一次索引 IO** | L0 满 100MB 后要 flush 到 L1，再由 `pindex_major_compaction` 合并到 L2 |
| **磁盘占用** | 索引文件本身占空间（与 key 数量和前缀长度相关） |
| **查询可能多一次 IO** | L2 未命中 cache 时要读磁盘（不过点查通常只命中一条，影响可控） |
| **后台任务抢资源** | pindex 合并线程与导入、compaction 抢 CPU/IO |
| **不能在本地表上 ALTER** | 选错了只能重建表 |

### 3.3 那什么时候该关掉？

| 场景 | 建议 |
|---|---|
| 单 tablet 行数不多（几十万以内）、重启可接受 | 可以关（省 IO、省磁盘） |
| 单 tablet 千万行级、重启时间敏感 | **必须开**（默认就是开） |
| 写入吞吐优先、且能接受重建 | 可关 |
| 存算分离 | 按 `persistent_index_type` 选 LOCAL / CLOUD_NATIVE |

> 3.3 的默认值是 **true**，说明官方认为"绝大多数场景应该开"。

---

## 4. 本次实测：没有触发落盘

| 项 | 值 | 结论 |
|---|---|---|
| 单 tablet 行数 | ~2 万 | 远小于 L0 上限（100MB） |
| 单 tablet 数据量 | ~600 KB | 同上 |
| 日志里 `persistent_index.cpp` | 没有我们 tablet 的记录 | **未触发 L1/L2 落盘** |
| `#dv` 字段 | 1~2 | delete vector 数量 |

所以本文关于 L1/L2 的部分是**源码 + 配置**，不是实测；
要观察需要把单 tablet 压到几千 MB（`l0_max_mem_usage` 默认 100MB 才会 flush）。

---

## 5. 怎么观察 / 怎么配

### 5.1 建表时指定

```sql
PROPERTIES (
    "enable_persistent_index" = "true"      -- 3.3 对 PK 表默认就是 true，可省略
)
```

我们这张表的实际输出（`2_2-detail_order_pk_demo.sql`）：

```text
"enable_persistent_index" = "true",
```

### 5.2 运行期观察

```bash
# 加载 / flush / merge
grep "persistent_index" be.INFO | tail -10

# 关键字段：l0_size / l0_capacity / l1_size / l2_size / memory
```

```sql
-- 索引占用的磁盘（间接反映 pindex 规模）
SELECT TABLET_ID, NUM_ROWSET, NUM_ROW, DATA_SIZE, INDEX_DISK, INDEX_MEM
FROM information_schema.be_tablets
WHERE TABLET_ID IN (...);
```

### 5.3 相关配置

```properties
# 内存侧
l0_min_mem_usage=2097152
l0_max_mem_usage=104857600
# 磁盘侧
l0_max_file_size=209715200
max_allow_pindex_l2_num=5
# 后台合并
pindex_major_compaction_num_threads=0        # 0=按 CPU 自动
pindex_major_compaction_limit_per_disk=1
pindex_major_compaction_schedule_interval_seconds=15
enable_pindex_minor_compaction=true
```

---

## 6. 面试问答

**Q1：persistent index 是什么？**
主键索引的磁盘持久化形态。主键索引本身是 `key → (rssid, rowid)` 的哈希索引，
持久化后分三级：L0 内存（≤100MB/tablet）→ L1 磁盘临时文件 → L2 持久化主数据。

**Q2：只有主键表有吗？**
功能上是的——只有主键表有主键索引。
但属性本身不限表模型：明细表写 `enable_persistent_index=true` 也能建成功，只是没有效果。
非 PK 表的默认值是 false。

**Q3：开它解决什么问题？**
四件事：① 重启不用重建索引（大表最痛的点）；② 内存占用从"与行数成正比"降到"≤100MB/tablet"；
③ 支持更大的单 tablet；④ 云原生场景可选 LOCAL/CLOUD_NATIVE。

**Q4：有什么代价？**
写入多一次索引落盘 IO（L0→L1→L2）、磁盘占用、cache miss 时查询多一次读、
pindex 后台合并任务会抢 CPU/IO。

**Q5：可以后来改吗？**
本地表**不能 ALTER**（`only support alter enable_persistent_index in shared_data mode`），
选错了只能重建表；存算分离表可以 ALTER。

**Q6：本次实验观察到落盘了吗？**
没有。单 tablet 才 2 万行 / 600KB，远低于 L0 上限 100MB，日志里没有 `persistent_index` 记录。
本文第 1.2、3 节关于 L1/L2 的内容是源码依据，不是实测。


# 我之前观察到 主键表在写入时，正在写入的table会把主键索引加载到内存，不写入的table不会加载，是这样吗
# 如果一个tablet的很大，那么主键索引会不会把内存撑爆？
---

# 7. 主键索引的加载时机与内存风险

## 7.1 「写入哪个 table 就加载哪个 table 的索引」——**对的**

### 7.1.1 代码依据：索引是「按 tablet 懒加载 + 缓存」

```cpp
// be/src/storage/update_manager.h:100
DynamicCache<uint64_t, PrimaryIndex>& index_cache() { return _index_cache; }
```

所有用到主键索引的地方都是"先问缓存要，没有才加载"：

```cpp
// tablet_updates.cpp 多处（commit/apply/compaction/查询）
auto index_entry = manager->index_cache().get_or_create(tablet_id);
```

| 触发场景 | 会不会加载 |
|---|---|
| 往这个 tablet 写数据（commit/apply） | ✅ 会 |
| 查询这个 tablet | ✅ 会 |
| compaction 处理这个 tablet | ✅ 会 |
| **完全不碰的 tablet** | ❌ **不加载** |
| BE 刚启动 | ❌ 不预热，等第一次访问 |

所以「正在写入的 table 会加载、不写入的不会」这个观察**准确**。

### 7.1.2 但有两个细节要补

**① 加载后会留在缓存里，不是写完就卸载**

`DynamicCache` 有容量上限，靠 **LRU 淘汰**：

```cpp
// dynamic_cache.h:334
bool _evict(size_t target_capacity, ...) {
    while (_size > target_capacity && itr != _list.end()) { ... }   // 从最久未用的开始淘汰
}
```

**② 容量上限是 BE 内存的一个比例**

```cpp
// update_manager.cpp:71
int64_t byte_limits = ParseUtil::parse_mem_spec(config::mem_limit, MemInfo::physical_mem());
int32_t update_mem_percent = std::max(std::min(100, config::update_memory_limit_percent), 0);
_index_cache.set_capacity(byte_limits * update_mem_percent / 100);      // 默认 60%
```

| 项 | 值 |
|---|---|
| `update_memory_limit_percent` | **60**（索引缓存最多占 BE 内存的 60%） |
| 独立 mem tracker | `index_cache` |
| 可观测指标 | `update_primary_index_num`、`update_primary_index_bytes_total` |

### 7.1.3 为什么这么设计

| 设计 | 好处 |
|---|---|
| 懒加载 | BE 启动不用预热所有 tablet 的索引（几万个 tablet 会启动几十分钟） |
| 按 tablet 粒度 | 索引天然按 tablet 隔离 |
| LRU + 容量上限 | 内存不会无限增长；冷 tablet 的索引让位给热 tablet |

> 一句话：**主键索引是"按需换入、按容量淘汰"的缓存，不是常驻内存。**

## 7.2 一个 tablet 很大，会不会把内存撑爆？

**分两种情况，结论完全不同。**

### 7.2.1 开了 persistent index（3.3 默认）：**不会撑爆，但可能抖动**

内存里只有这些：

| 组成 | 上限 |
|---|---|
| 每个 tablet 的 **L0** 缓冲 | `l0_max_mem_usage = 100MB`（per tablet） |
| 索引主体（L1/L2） | **在磁盘上**，不进内存 |
| 换入的 L2 block | 受 `index_cache` 容量（60% 内存）约束 |

所以单个 tablet 再大，也只是"磁盘上的索引文件变大"，不会整份塞进内存。

**但有一个新的风险：cache 抖动（thrashing）**

```
多个大 tablet 同时活跃
   → 每个索引都很大，cache 装不下
   → 频繁换入换出
   → 每次访问都 miss、都要读 L2
   → 导入/查询变慢（但不会 OOM）
```

### 7.2.2 关了 persistent index：**可能真的撑爆**

这时整份主键索引**只能常驻内存**，大小与 key 数量成正比：

| tablet 规模 | 索引内存（粗略） | 风险 |
|---|---|---|
| 百万行 | 几十 MB | 可接受 |
| 千万行 | 数百 MB ~ 1GB+ | 多个 tablet 同时活跃就危险 |
| 上亿行 | 数 GB | **必然撑爆** |

而且就算没撑爆物理内存，也会超过 `index_cache` 的 60% 上限 → 反复淘汰重建 → 导入性能塌方。

**这就是 persistent index 存在的根本原因**：把"索引必须常驻内存"变成"内存只留 L0"。

### 7.2.3 还有一处容易被忽略：L0 是 per-tablet 的

```
内存下限风险 = 并发活跃 tablet 数 × l0_max_mem_usage(100MB)
```

30 个 tablet 同时导入 → 理论上限 3GB 的 L0 缓冲。
所以**控制并发导入数**和控制单 tablet 大小同样重要。

### 7.2.4 完整对照

| 场景 | 是否 OOM | 主要表现 |
|---|---|---|
| persistent=true + 大 tablet + 低并发 | ❌ 不会 | 正常 |
| persistent=true + 多个大 tablet + 高并发 | ❌ 不会 OOM | **cache 抖动、导入变慢** |
| persistent=false + 大 tablet | ✅ **可能 OOM** | 索引涨到内存上限，进程被杀或导入失败 |
| persistent=false + 中等 tablet + 高并发 | ⚠️ 可能 | 超过 60% cache 上限后反复重建 |

### 7.2.5 怎么观察与怎么调

**观察**：

```bash
# ① 索引缓存占用（独立 tracker "index_cache"）
curl -s http://<be>:8040/metrics | grep -E "update_primary_index_(num|bytes_total)"

# ② BE daemon 日志里的内存分布
grep -i "index_cache\|update" be.INFO | tail -10

# ③ persistent index 的 L0/L1/L2 规模
grep "persistent index" be.INFO | tail -5
#   l0_size/l0_capacity/l1_size/l2_size/memory
```

**调整**：

| 目的 | 手段 |
|---|---|
| 降低索引缓存占用 | 调小 `update_memory_limit_percent`（默认 60） |
| 减少 L0 内存 | 调小 `l0_max_mem_usage`（默认 100MB） |
| 减少并发活跃 tablet | 降低导入并发（多表并行导入最伤） |
| 控制单 tablet 规模 | 桶数按 1~10GB/tablet 设计（见 [8-存储结构](8-存储结构.md)） |

## 7.3 面试问答

**Q1：主键表的索引是启动时全量加载吗？**
不是。`UpdateManager::index_cache()` 按 tablet 懒加载（`get_or_create(tablet_id)`），
只有被写入/查询/compaction 碰到的 tablet 才加载；不活跃的按 LRU 淘汰。

**Q2：索引缓存有多大？**
`mem_limit × update_memory_limit_percent`，默认 **60%**；独立 mem tracker `index_cache`；
指标 `update_primary_index_num` / `update_primary_index_bytes_total`。

**Q3：超大 tablet 会不会把内存撑爆？**
开 persistent index（默认）：**不会**——主体在 L1/L2 磁盘，内存只留 L0（≤100MB/tablet）；
风险变成 cache 抖动（频繁换入换出 → 变慢）。
不开：**会**——整份索引必须常驻内存，千万行以上就很危险。

**Q4：并发导入很多表时要注意什么？**
L0 是 per-tablet 的（100MB/tablet），30 个 tablet 并发理论上限就是 3GB；
同时多个大 tablet 的索引会挤占 60% 的 cache，导致抖动。所以要控制并发与单 tablet 规模。

**Q5：怎么判断已经在抖动了？**
`index_cache` 占用贴着上限、`update_primary_index_bytes_total` 高位、
导入耗时上升但 CPU/IO 没有打满、日志里 persistent index 的加载变频繁。
