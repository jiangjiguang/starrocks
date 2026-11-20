# 12_1 · SR on Hive 集群 BE crash 分析

> 依据：`12-SR_on_Hive集群BE crash问题排查.md` 的 be.out 片段 + SR 3.3.6 源码。
> 结论分级：**已证实**（日志/源码直接对应）/ **高置信推断** / **待补证**。

---

## 一、结论先行

> **这不是一次"代码算错"的崩溃，而是"缓存内存配额失控 + 机器资源耗尽"导致的崩溃。**
>
> 最刺眼的一组数字：**`datacache` 占用 221 GB**、`jemalloc_metadata` 16.5 GB、`load average` 一度 **1750**。
> 在这种状态下，BE 已经无法正常创建线程/分配资源
> （日志里的 `std::system_error: Resource temporarily unavailable`），
> 随后在 `FragmentExecutor::execute` 里踩到空指针（`SIGSEGV @0x58`），进程崩溃。

一句话因果：

```
datacache 无上限 → 吃到 221GB → 内存/线程资源耗尽
   → 线程创建失败（EAGAIN）→ std::system_error
   → execute 里空指针（0x58）→ SIGSEGV → 崩溃报告本身也不完整
```

---

## 二、现场数据：三个异常

### 2.1 最大异常：`datacache` 221 GB

```text
tracker:datacache consumption: 221371468792     ≈ 206 GiB（十进制 221 GB）
```

对照同一份日志里的其它项：

| Tracker | 占用 | 评价 |
|---|---|---|
| **datacache** | **221 GB** | **异常** |
| jemalloc_metadata | 16.5 GB | 偏高（约占 datacache 的 7.5%） |
| jemalloc_fragmentation | 3.6 GB | 碎片显著 |
| page_cache | 3.7 GB | 正常 |
| query_pool | 75 MB | 很低 |
| metadata（全部） | 50 MB | 很低 |

**关键对比**：业务侧用量（query 75MB、load 0、metadata 50MB）都很低，
**几乎所有内存都被 datacache 吃掉了**。

### 2.2 为什么缓存能吃到 221 GB：默认配额解析成 0

源码路径：

```cpp
// starrocks_be.cpp: 初始化 datacache
int64_t mem_limit = MemInfo::physical_mem();
if (global_env->process_mem_tracker()->has_limit()) {
    mem_limit = global_env->process_mem_tracker()->limit();
}
RETURN_IF_ERROR(DataCacheUtils::parse_conf_datacache_mem_size(
        config::datacache_mem_size, mem_limit, &cache_options.mem_space_size));
```

```cpp
// config.h:1131
CONF_mString(datacache_mem_size, "0");      // ← 默认值是字符串 "0"
```

`ParseUtil::parse_mem_spec("0", limit)` 会把 `"0"` 当作数字 **0**（不是"百分比 0"），
于是 `mem_space_size = 0`，再原样传给 starcache：

```cpp
// starcache_wrapper.cpp:29
opt.mem_quota_bytes = options.mem_space_size;   // 0
```

**推断**：`mem_quota_bytes = 0` 在缓存侧等价于"**不限制/自动**"，
于是缓存随查询一路涨到 221 GB。

> ⚠️ 这一条需要现场确认：`be.conf` 里到底有没有显式配置 `datacache_mem_size`。
> 如果没配，默认 "0" 就是当前状态；如果配了，看配的是多少。

### 2.3 第二异常：`load average 1750`

```text
load average: 244.79, 1750.30, 1189.70
```

| 时间窗 | 值 | 含义 |
|---|---|---|
| 1 分钟 | 244.79 | 当前仍很高 |
| **5 分钟** | **1750.30** | **刚才的峰值，灾难级** |
| 15 分钟 | 1189.70 | 持续高压 |

**5 分钟均值 1750 远高于 1 分钟 244**，说明风暴发生在崩溃前几分钟、刚开始回落。

这台机器上跑着 8 核还是 64 核都不重要——**load 1750 意味着大量线程在排队或处于 D 状态**。
这正是"创建线程失败"的土壤。

### 2.4 第三异常：配置项根本不认识

```text
Ignored unknown config: default_rowset_type
Ignored unknown config: enable_starrocks_on_hive
Ignored unknown config: datacache_disk_path
Ignored unknown config: datacache_meta_path
```

我在 3.3.6 源码里核对过：

| 配置项 | 3.3.6 是否存在 |
|---|---|
| `enable_starrocks_on_hive` | ❌ 不存在 |
| `datacache_disk_path` | ❌ 不存在 |
| `datacache_meta_path` | ❌ 不存在 |
| `default_rowset_type` | ❌ 已废弃 |

**含义**：这份 `be.conf` 是照着**别的版本/别的文档**写的。
**如果 `datacache_disk_path` 本意是限制缓存目录，那它根本没生效**——
缓存走了默认路径（每个 storage_root 下的 `datacache/`），磁盘配额也可能没设。

---

## 三、崩溃点解读

### 3.1 栈在说什么

```text
PC: @ 0x400e56b  starrocks::pipeline::FragmentExecutor::execute(ExecEnv*)
SIGSEGV (@0x58)
...
terminate called after throwing an instance of 'std::system_error'
  what():  Resource temporarily unavailable
```

### 3.2 `0x58` 是空指针偏移

`SIGSEGV (@0x58)` 是一个**很小的地址**，典型含义是"空指针 + 成员偏移"，
不是随机野指针，也不是栈溢出（那会落在栈地址附近）。

对照 `execute()` 的第一行：

```cpp
Status FragmentExecutor::execute(ExecEnv* exec_env) {
    ...
    auto* profile = _fragment_ctx->runtime_state()->runtime_profile();   // ← 两次解引用
```

```cpp
// fragment_context.h
RuntimeState* runtime_state() const { return _runtime_state.get(); }
```

两种可能，都指向"空"：

| 可能 | 现象 |
|---|---|
| `_fragment_ctx` 为空 | `_fragment_ctx->runtime_state()` 在 `0 + offset(_runtime_state)` 处崩 |
| `_fragment_ctx->runtime_state()` 为空 | `->runtime_profile()` 在 `0 + offset(...)` 处崩 |

`0x58` 恰好是一个"对象内偏移"的量级，因此**更可能是其中一个指针为空**。

### 3.3 为什么会在 `execute` 里为空

`_exec_plan_fragment_by_pipeline` 的逻辑是：

```cpp
pipeline::FragmentExecutor fragment_executor;                     // 栈上对象
auto status = fragment_executor.prepare(exec_env, t_common_param, t_unique_request);
if (status.ok()) {
    return fragment_executor.execute(exec_env);                   // 只有 prepare OK 才执行
}
```

正常情况下 `_fragment_ctx` 已经建好。所以"为空"要么是：

1. **prepare 部分成功但状态不完整**（异常路径）；
2. **并发取消/清理**把上下文释放掉了（`_fail_cleanup` 会把 `_fragment_ctx.reset()`）；
3. 在**资源耗尽**（`std::system_error`）时，某个 `make_shared`/状态设置被跳过。

> 这三个方向都需要 core dump 才能定论。**但可以确定的是：这是"结果"，不是"起因"。**

### 3.4 `std::system_error: Resource temporarily unavailable` 才是关键

`std::system_error` + `EAGAIN`（Resource temporarily unavailable）在 BE 里最常见的来源是
**线程创建失败**（`pthread_create` 返回 EAGAIN）。

对应的三种耗尽：

| 耗尽类型 | 检查方式 |
|---|---|
| `ulimit -u`（用户最大进程/线程数） | `ulimit -u` |
| cgroup `pids.max` | `cat /sys/fs/cgroup/pids.max` |
| 内存不足导致线程栈分配失败 | `cat /proc/<pid>/status` 看 `Threads`、`VmRSS` |

**结合 load 1750 与 datacache 221GB，这三者极可能同时触顶。**

### 3.5 崩溃报告本身也不完整

日志里出现：

```text
terminate called after throwing an instance of 'std::system_error'
```

紧跟在**信号处理栈的中间**。说明信号处理链（JVM chained → glog）在运行过程中
**又抛出了异常**（也是资源问题），于是 `terminate` → 又一次 abort。
这就是为什么这份 be.out 看起来"又像 SIGSEGV 又像 terminate"——
**进程在崩溃处理过程中二次失败了。**

---

## 四、因果链重建（高置信）

```text
① datacache_mem_size 默认为 "0" → 配额未限制
        ↓
② 外表查询（SR on Hive）持续把 block 灌进 datacache
        ↓
③ datacache 涨到 221GB，jemalloc metadata 涨到 16.5GB（碎片 3.6GB）
        ↓
④ 物理内存见底 → 大量线程阻塞/换页 → load average 冲到 1750
        ↓
⑤ 新 fragment 要创建线程/分配资源 → pthread_create 返回 EAGAIN
        ↓
⑥ execute 路径抛 std::system_error，同时 _fragment_ctx 状态不完整
        ↓
⑦ 空指针解引用 → SIGSEGV @0x58
        ↓
⑧ 信号处理链里再次抛异常 → terminate → 进程崩溃
```

**每一步都有日志或源码支撑**，只有⑥→⑦的"哪一步让它变成空指针"需要 core dump。

---

## 五、解决方案

### 5.1 立即（当天）

| # | 动作 | 说明 |
|---|---|---|
| 1 | 重启 BE 恢复 | 清掉 221GB 缓存与 16.5GB jemalloc 元数据 |
| 2 | **显式设置 `datacache_mem_size`** | 例如物理内存的 **20%~30%**，或绝对值 `32G`；**不要留 "0"** |
| 3 | 显式设置 `datacache_disk_size` | 避免磁盘缓存无限增长 |
| 4 | 清理旧缓存目录 | 每个 storage_root 下的 `datacache/`（重启前删，避免继续撑） |
| 5 | 检查线程上限 | `ulimit -u` 调到 10 万级；`pids.max` 同理 |

### 5.2 短期（这一周）

| # | 动作 | 说明 |
|---|---|---|
| 1 | **清理无效配置**：`enable_starrocks_on_hive`、`datacache_disk_path`、`datacache_meta_path`、`default_rowset_type` | 它们不生效，容易误以为已经限制了缓存 |
| 2 | 控制外表查询并发 | load 1750 说明同时跑的 fragment 太多 |
| 3 | 开启 core dump（`ulimit -c unlimited` + `kernel.core_pattern`） | 下次崩了才有现场 |
| 4 | 监控三项指标 | `datacache` 占用、`load average`、`Threads` 数量 |
| 5 | 用 `datacache` 相关 metrics 建告警 | 超过阈值（如 30% 物理内存）就报警 |

### 5.3 长期

| 方向 | 做法 |
|---|---|
| **版本/配置对齐** | be.conf 从当前版本模板重生成，避免"配了但不生效" |
| **缓存容量规划** | 按"物理内存 − 查询峰值 − 系统预留"倒推 datacache 上限 |
| **容器资源** | 固定 cpuset（日志已提示 `Number of CPUs detected is not deterministic`），避免 jemalloc arena 行为异常 |
| **压测** | 复现"外表高并发 + 缓存增长"场景，验证配额生效 |
| **升级** | 3.3.6 之后版本对 datacache 内存管理与 OOM 防护有改进 |

### 5.4 一个容易被忽略的点：jemalloc 的 CPU 检测

```text
<jemalloc>: Number of CPUs detected is not deterministic. Per-CPU arena disabled.
```

含义：进程看到的 CPU 数量**不稳定**（常见于容器 cpuset/亲和性被动态修改）。
后果是 jemalloc 关闭了 per-CPU arena，**分配竞争与碎片都会变差**——
这与 16.5GB 的 `jemalloc_metadata`、3.6GB 的碎片是互相印证的。

**建议**：容器固定 CPU 配额，不要让 cpuset 在运行期变化。

---

## 六、还需要补的证据（决定能否"定案"）

| # | 缺什么 | 能回答什么 |
|---|---|---|
| 1 | **core dump** | `0x58` 到底是哪个指针为空（`_fragment_ctx` 还是 `_runtime_state`） |
| 2 | `be.conf` 里 `datacache_mem_size` / `datacache_disk_size` 的实际值 | 确认"配额为 0"这个推断 |
| 3 | `/proc/<pid>/status` 的 `Threads`、`VmRSS`、`VmSwap` | 确认线程/内存耗尽 |
| 4 | `ulimit -u`、`pids.max` | 确认 EAGAIN 的来源 |
| 5 | 崩溃前 5 分钟的查询并发数 | 确认 load 1750 的来源 |
| 6 | 机器物理内存大小 | 判断 221GB 缓存是否已超 50% |

---

## 七、面试问答

**Q1：这次 BE crash 的根本原因是什么？**
datacache 内存配额未生效（默认 "0" → 不限制），缓存增长到 221GB，
把机器资源推到极限（load 1750），最终线程/内存分配失败并触发空指针崩溃。

**Q2：为什么说是"资源耗尽"而不是"代码 bug"？**
日志里有 `std::system_error: Resource temporarily unavailable`（EAGAIN，典型的线程/资源耗尽），
且 load average 一度 1750。空指针只是资源耗尽后的**结果**。

**Q3：`SIGSEGV @0x58` 说明什么？**
小地址 = 空指针 + 成员偏移。`FragmentExecutor::execute` 第一行就要解引用
`_fragment_ctx->runtime_state()`，所以大概率是这两者之一为空。

**Q4：为什么崩溃报告看着很乱（既有 SIGSEGV 又有 terminate）？**
信号处理链（JVM → glog）在运行中又抛了 `std::system_error`，
导致 `terminate` 二次失败。**进程是在"处理崩溃时"再次崩掉的。**

**Q5：最该先改的一条配置是什么？**
`datacache_mem_size`：从默认 "0" 改成明确的上限（如 32G 或物理内存 30%）。
同时清掉那些"不认识"的配置项，避免误以为已经限制过。

**Q6：为什么会出现"配了但不生效"？**
`enable_starrocks_on_hive`、`datacache_disk_path` 在 3.3.6 **不存在**，
启动日志里的 `Ignored unknown config` 就是证据。配置必须对齐版本。
