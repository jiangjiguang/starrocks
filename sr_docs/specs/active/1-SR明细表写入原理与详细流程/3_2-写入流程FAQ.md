# 3_2 · 写入流程 FAQ

> 依据：SR 3.3.6 源码 + 本次真实日志（txn 902195/902196/902197，1000 行）。
> IP、账号已打码；BE 用 BE-A / BE-B / BE-C 指代。

---

# 1. delta writer 链路 与 NodeChannel 链路，到底怎么区分？

**核心一句：它们不是两条链路，而是「同一次 RPC 的两端」。**

- **NodeChannel 在发送端**（coordinator BE 进程内）
- **DeltaWriter 在接收端**（每台 BE 进程内，包括 coordinator 自己）

## 1.1 一张图看清

```
                      ┌──────────── coordinator BE-A ────────────┐
                      │                                          │
  数据进来 →          │  OlapTableSink                           │
（FILE_SCAN）         │    └── IndexChannel（明细表只有 1 个）      │
                      │          ├── NodeChannel(BE-A) ──┐        │
                      │          ├── NodeChannel(BE-B) ──┼── brpc add_chunk
                      │          └── NodeChannel(BE-C) ──┘        │
                      └──────────────────────────────────────────┘
                                          │
        ┌─────────────────────────────────┼─────────────────────────────────┐
        ▼                                 ▼                                 ▼
  ┌─ BE-A ─────────────┐         ┌─ BE-B ─────────────┐         ┌─ BE-C ─────────────┐
  │ LocalTabletsChannel│         │ LocalTabletsChannel│         │ LocalTabletsChannel│
  │   └ DeltaWriter×30 │         │   └ DeltaWriter×30 │         │   └ DeltaWriter×30 │
  │      ├ Primary ✅  │         │      ├ Primary ✅  │         │      ├ Primary ✅  │
  │      └ Secondary ❌│         │      └ Secondary ❌│         │      └ Secondary ❌│
  │         ↓          │         │                    │         │                    │
  │   MemTable→Seg→Rowset        │   （secondary 收 segment 复制）                    │
  └────────────────────┘         └────────────────────┘         └────────────────────┘
```

## 1.2 两侧职责对照

| 维度 | NodeChannel（发送端） | DeltaWriter（接收端） |
|---|---|---|
| 所在进程 | **只有 coordinator BE** 有 | **每台 BE 都有** |
| 数量 | 目的 BE 数（本例 3 个） | 本 BE 本地副本数（本例各 30 个） |
| 管什么 | 「把属于某台 BE 的行打包发出去」 | 「把收到的行写进某个 tablet」 |
| 关键方法 | `add_chunk` / `commit` / `close` | `init` / `write` / `flush` / `commit` |
| profile 指标 | `SendDataTime`、`RpcClientSideTime`、`WaitResponseTime` | 对端上报的 `RpcServerSideTime` |
| 失败表现 | `RPC error`、`Channel closed` | `Fail to write chunk`、`mem limit exceeded` |

## 1.3 ⚠️ 最容易混的一点：日志里有**两处**「commit N tablets」，含义完全不同

| 日志 | 在哪台机器 | 打印的含义 | 本例数值 |
|---|---|---|---|
| `tablet_sink_index_channel.cpp:825` **OlapTableSink ... commit N tablets** | 只有 coordinator | **commit info 的条数**（= tablet × 副本） | **12 / 9 / 9** |
| `local_tablets_channel.cpp:593` **LocalTabletsChannel ... commit N tablets** | 每台 BE | **本机作为 primary 的 tablet 数** | **4 / 3 / 3** |

代码依据（发送端那行的 `N` 用的是 `_tablet_commit_infos.size()`，不是 tablet 去重数）：

```cpp
// tablet_sink_index_channel.cpp:817-827
_tablet_commit_infos.emplace_back(std::move(commit_info));   // 每条 (tablet, backend) 都进来
if (tablet_ids.size() < 128) { tablet_ids.insert(commit_info.tabletId); }  // 打印用：去重
LOG(INFO) << "OlapTableSink ... commit " << _tablet_commit_infos.size()    // ← 12/9/9 是条数
          << " tablets: " << commit_tablet_id_list_str;                    // ← 列表是去重后的 tablet id
```

验证这个解释（数字完全对得上）：

| NodeChannel | 承载的 tablet（去重后 4/3/3 个） | commit info 条数 |
|---|---|---|
| → BE-A | 135252, 135216, 135228, 135240（4 个） | 4 × 3 副本 = **12** |
| → BE-B | 135224, 135236, 135248（3 个） | 3 × 3 = **9** |
| → BE-C | 135220, 135232, 135244（3 个） | 3 × 3 = **9** |
| 合计 | **10 个 tablet** | **30** = FE 侧 `tabletCommitInfos size: 30` |

而 BE-A 上 `LocalTabletsChannel commit 4 tablets` 的 4 个 id，与 NodeChannel→BE-A 那行列出的 4 个 id **完全一致**——
因为「谁的 primary 在 BE-A」，谁的数据就由 BE-A 写入、也由 BE-A 上报提交。

**一句话记住**：`12/9/9` 是「副本级条数」，`4/3/3` 是「tablet 级个数」，两者差 3 倍 = 副本数。

## 1.4 一次 add_chunk 在两侧各留下什么

| 阶段 | 发送端（coordinator） | 接收端（每台 BE） |
|---|---|---|
| 建通道 | `NodeChannel` 构造，带 tablet→BE 映射 | `open 30 delta writer` |
| 发数据 | `add_chunk` → `PackChunkTime` / `SendRpcTime` | `DeltaWriter::write` → `MemTable::insert` |
| 等确认 | `WaitResponseTime`、`RpcClientSideTime` | `RpcServerSideTime` 上报 |
| 提交 | `NodeChannel::commit` | `DeltaWriter::commit` → rowset |
| 收尾 | 汇总 `_tablet_commit_infos` → 交给 FE | 无数据 tablet 发 `cancel` |

## 1.5 为什么这个设计容易让人晕

因为**同一个 tablet 在两个视角下都出现**：

- 从 coordinator 看：`tablet 135252` 是「要发给 BE-A 的一行数据」；
- 从 BE-A 看：`tablet 135252` 是「本机一个 delta writer 对应的本地副本」。

**一个是「路由目标」，一个是「落地对象」**，名字相同、角色不同。这也是为什么日志里同一批 tablet id 会在三台 BE 上都出现。

---

# 2. tablet 有 3 个副本、分属 3 个 BE，它们的 tabletId 相同吗？

**相同。** 一个 tablet 只有 **一个 tabletId**，它的多个副本共享这个 id，靠 `replicaId` + `backendId` 区分。

## 2.1 数据模型

| 概念 | 唯一标识 | 数量（本例） |
|---|---|---|
| tablet（逻辑分桶单元） | `tabletId` | 10（命中分区）× 3 分区 = 30 |
| replica（副本） | `replicaId`（全局唯一）+ `backendId` | 30 × 3 = 90 |
| 一次提交信息 | `(tabletId, backendId)` 二元组 | 30（= 10 tablet × 3 副本） |

## 2.2 三条证据

**证据 1：三台 BE 的 `open` 日志里是同一批 tabletId**

```
BE-A: open 30 delta writer: [135252:1][135184:2][135180:1]...
BE-B: open 30 delta writer: [135252:2][135184:1][135180:2]...
BE-C: open 30 delta writer: [135252:2][135184:2][135180:2]...
        ↑ tabletId 相同，冒号后的副本角色不同
```

**证据 2：FE 的提交信息是 `(tabletId, backendId)` 对**

```
prepareTransaction ... tabletCommitInfos size: 30     ← 10 个 tablet × 3 个 backend
```

代码里 `commit_info.backendId = tablet.node_id()`（`tablet_sink_index_channel.cpp:796`），
即每条提交信息都带 backend 维度。

**证据 3：FE 元数据里 `Tablet` 聚合 `Replica` 列表**

```java
// catalog/Tablet.java
public abstract List<Replica> getAllReplicas();   // 一个 tablet 对应多个 replica
```

## 2.3 面试怎么答

> tabletId 是**逻辑单元**的标识，不是副本的标识。3 副本共享同一个 tabletId，
> 各副本有独立的 replicaId 与 backendId。所以「同一 tablet 的 3 份数据」在元数据上是
> 1 个 Tablet + 3 个 Replica；在 BE 磁盘上则是**3 个独立目录**（各存一份 segment）。
>
> 判断某个 tablet 健康度时要带 backend：`ADMIN SHOW REPLICA STATUS FROM db.tbl WHERE TabletId = 135252`。

---

# 3. 明细表写入的 bug 与排查案例（面试常问）

以下 8 个案例都按「现象 → 定位 → 根因 → 处理」组织，且都能在我们这套 demo 上复现或对照。

## 案例 1：label 重复 → 数据被悄悄翻倍

| | 内容 |
|---|---|
| 现象 | 客户端超时后重试，第二次返回 `Label Already Exists`；或者两次都成功但 `count(*)` 翻倍 |
| 定位 | `SHOW PROC '/stream_loads'` 看 label；FE 日志 `begin transaction ... with label` |
| 根因 | **明细表没有唯一约束**，同 label 只保证「同一事务不重复」；换了 label 就会再写一份 |
| 处理 | ① 重试**必须复用同一 label**（幂等）；② 换数据前先 `SHOW LOAD`/查 txn 状态；③ 业务侧用 `label = 业务主键 + 日期` |

> 这是明细表最常见的生产事故：**导入逻辑本身不幂等，靠 label 提供唯一性**。

## 案例 2：过滤行数超限 → "too many filtered rows"

| | 内容 |
|---|---|
| 现象 | 返回 `Status: Fail`，`Message: too many filtered rows`，`NumberFilteredRows` 很大 |
| 定位 | 返回 JSON 里的 **`ErrorURL`**，`curl` 下来看具体哪行哪列错 |
| 根因 | 类型不匹配（字符串塞 int）、超长（varchar(32) 塞了 40 字符）、精度溢出（decimal(10,2)）、日期格式非法 |
| 处理 | ① 调 `max_filter_ratio`（如 0.1）容忍少量脏数据；② 打开 `strict_mode=false` 让非法值转 NULL；③ 修上游数据 |

## 案例 3：分区不存在 → "no partition for this tuple"

| | 内容 |
|---|---|
| 现象 | 整批失败，错误含 `no partition` |
| 定位 | `SHOW PARTITIONS FROM db.tbl`；对照数据里的 `dt` 取值 |
| 根因 | 分区是**显式 RANGE** 且 `dynamic_partition.enable=false`，数据日期超出已建范围（我们的表只建了 2026-11-14~16） |
| 处理 | ① 打开 `dynamic_partition.enable=true`；② 或先 `ALTER TABLE ADD PARTITION`；③ 或校验上游日期 |

> 我们这次就踩过：表建了 3 天分区，灌别的时间必须报错。

## 案例 4：副本不健康 / quorum 凑不齐 → publish 卡住

| | 内容 |
|---|---|
| 现象 | 导入 `Status: Publish Timeout`，或 FE 的 `finishTransaction` 迟迟不出现 |
| 定位 | `ADMIN SHOW REPLICA STATUS FROM db.tbl WHERE TabletId=?` 看 `Status=BAD`；`SHOW PROC '/backends'` 看某台 BE 掉线；FE 日志 `wait for publish cost` 变大 |
| 根因 | 3 副本 `quorum=MAJORITY`，2 份成功即可；但若某台 BE 磁盘满/进程挂，可能只剩 1 份 |
| 处理 | ① 修 BE；② 紧急情况 `ADMIN SET REPLICA STATUS PROPERTIES("tablet_id"="x","backend_id"="y","status"="bad")` 让 FE 跳过坏副本；③ 事后 `ADMIN REPAIR TABLE` |

## 案例 5：内存超限 → "Memory limit exceeded"

| | 内容 |
|---|---|
| 现象 | 导入中途失败，BE 日志含 `memory limit exceeded` / `memtable flush` 频繁 |
| 定位 | BE 日志 `DeltaWriter` 的 flush 记录；`load_mem_limit`、`query_mem_limit` 配置；profile 的 `InstancePeakMemoryUsage` |
| 根因 | 单个 memtable 达 `write_buffer_size`(100MB) × 90 个 tablet，或并发导入太多 |
| 处理 | ① 客户端加 `-H "load_mem_limit: xxx"`；② 降并发；③ 增大 BE `mem_limit`；④ 拆小批 |

## 案例 6：分桶列选错 → 数据倾斜（**我们的 2-demo.sql 就是反例**）

| | 内容 |
|---|---|
| 现象 | 导入越来越慢；某几个 tablet 数据量是别人的 10 倍；compaction 长期打不完 |
| 定位 | `SHOW DATA` 看各表大小；`SHOW TABLETS FROM tbl` 看单 tablet 行数分布；`SHOW PROC '/compactions'` 看 score |
| 根因 | 分桶列基数低、或用了常量（默认值）。**反例：`DISTRIBUTED BY HASH(dt, city_id)`** —— 同一分区内 `dt` 恒定，等价于只按 `city_id` 分桶；`city_id` 基数低且默认 0，倾斜严重 |
| 处理 | 换成高基数且分布均匀的列（如 `order_id`）；或调大桶数；已建表需重建（`CREATE TABLE ... AS SELECT` 或新建表导数据） |

## 案例 7：索引引入写入放大 → compaction 追不上

| | 内容 |
|---|---|
| 现象 | 加索引后 `CloseWaitTime` 变长、BE 的 compaction 任务常驻、查询反而变慢（IO 被 compaction 吃满） |
| 定位 | profile `CloseWaitTime` 对比；`SHOW PROC '/compactions'`；BE `/metrics` 里 `grep compaction`；`information_schema` 的 `DATA_SIZE` 对比 |
| 根因 | BITMAP 每 segment 建、NGRAMBF 每 page 建、GIN 倒排把 segment 撑大 → 写放大 → compaction 更重 |
| 处理 | ① 只给真正需要的列建；② 定期 `SHOW INDEX` 复查；③ 评估是否该用 ZoneMap + 排序键代替 |

> 这条正是我们阶段 B 要做实的内容：demo（带索引）vs plain（无索引）对比 `CloseWaitTime` / segment 大小 / compaction 次数。

## 案例 8：桶太多 → 小文件与频繁 compaction

| | 内容 |
|---|---|
| 现象 | 表不大但 tablet 特别多；每次导入都触发 compaction；`SHOW PROC '/compactions'` 里全是小 score 任务 |
| 定位 | `SHOW TABLETS` 数 tablet；看单 tablet 数据量（`DATA_SIZE / tablet 数`） |
| 根因 | 单 tablet 数据量只有几 MB，远小于建议的 1~10 GB；每次导入都产生 N 个 rowset |
| 处理 | 按「单分区数据量 / 1GB」定桶数，并取 BE 数的整数倍；已建表可 `ALTER TABLE ... SET ("dynamic_partition.buckets"="6")` 影响**新分区** |

> 我们的 `detail_order_dup_b6` 就是为了和 10 桶做这个对照。

## 加分：三条通用排查路径（背下来）

| 视角 | 命令 / 日志 | 能回答什么 |
|---|---|---|
| 客户端 | 返回 JSON：`Status` / `Message` / `NumberFilteredRows` / `ErrorURL` | 成没成、滤了多少、错在哪行 |
| FE | `grep <label> fe.log`：begin → prepare → commit → finish | 卡在哪一阶段（写入 / 提交 / 发布） |
| BE | `grep <txn_id> be.INFO`：open → commit → cancel → publish + profile | 写没写、谁写的、慢在哪 |
| 表 | `SHOW PROC '/compactions'`、`ADMIN SHOW REPLICA STATUS`、`SHOW TABLETS` | 副本健康、小文件、倾斜 |

**判断「导入慢」的三步法**：

1. profile 里 `FILE_SCAN_NODE` 占比高 → **链路/客户端**问题（我们这次 93%）
2. `CloseWaitTime` 高 → **BE 提交/索引/磁盘**问题
3. `RpcClientSideTime - RpcServerSideTime` 大 → **跨 BE 网络**问题
