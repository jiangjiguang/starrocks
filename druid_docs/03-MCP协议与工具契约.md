# 03 · MCP 协议与工具契约

> 这是**复刻时最硬的接口**：工具名、入参、出参、错误码错一个，下游 Agent 就调不通。
> 本篇把 11 个工具逐个列成契约表，并给出「怎么注册才不会被绕过」的机制说明。
>
> 判别标准：**读完本篇，应当能写出这 11 个工具的 handler 和它们的契约测试，而不需要再看别的文档。**

---

## 1. 协议层

| 项 | 约定 |
|---|---|
| 协议 | MCP（Model Context Protocol），基于 `mark3labs/mcp-go` 封装 |
| 传输 | **只有 Streamable HTTP 一种**，单端点 `/mcp`（`:8080`） |
| 方法语义 | `POST` = 所有 MCP 调用；`DELETE` = 终止会话；**`GET` 返回 405**（本服务不提供服务端→客户端的 SSE 长流） |
| 会话 | **无状态**：`Mcp-Session-Id` 只用于协议对齐，服务端不保存、无有效期，**任意副本可服务任意请求** |
| 握手 | 客户端先 `initialize` 拿 session id，再发 `notifications/initialized` |
| 认证 | 见 [04-认证与授权](04-认证与授权.md)；管理面 `/healthz` `/readyz` `/metrics` **永不读认证头** |
| 单次时长 | 凭据有效期（`auth.max_credential_age`）是真正的硬上限，过期返回 401 |
| 管理面 | `:9090`，**不对外** |

> **为什么必须无状态**：多副本部署时，若会话有服务端状态，就必须做会话粘性；
> 一旦粘性失效（扩容、滚动发布、LB 抖动），调用会莫名 404。CMDB/清单刷新也是同理——
> 让每个副本都能独立回答请求，比共享一个会话表便宜得多。

## 2. 注册机制：为什么绕不过 `mcpkit`

所有工具都经同一入口注册，**禁止直接调用底层 SDK 的 `AddTool`**：

```
mcpkit.NewToolSpec(tool, behavior, outputMode, handler)  →  mcpkit.Registry.RegisterTool(spec)
                                                              ↑
                                          registry.RegisterTool 统一套上：
                                          schema 发布 · 入参校验 · 超时 · 输出上限 ·
                                          panic 恢复 · 错误分类 · 指标/tracing
```

注册表本身还有两条**启动期**保证：

| 保证 | 实现 | 复刻时的意义 |
|---|---|---|
| 名字唯一 | 注册前按 name 排序，**相邻重名直接启动失败** | 不会出现「后注册的静默覆盖前一个」 |
| 顺序确定 | 注册表按 name 排序后依次注册 | 启动日志、`tools/list` 输出稳定可 diff |

## 3. 通用契约

### 3.1 参数

| 规则 | 说明 |
|---|---|
| `target` 必填 | 填机器名或 IP；先在目标清单里精确查，未命中按 host 直连（若开了严格模式则拒绝） |
| 数值参数用 **int 类型** | `pid` / `count` / `limit` 在 Go 结构体里是 `int`，**类型系统保证它进不了 shell 语法** |
| 必填由**非 `omitempty`** 决定 | 结构体字段不加 `omitempty` → 发布出去的 schema 里就是 required |
| schema **严格** | 传任何未声明字段 → `invalid_argument`（`additionalProperties: false`） |
| 越界钳制而非报错 | `count` 超过上限时**截断到上限**，不返回错误 |

### 3.2 错误契约（只有 5 个码）

| 码 | 触发场景 | 调用方该做什么 |
|---|---|---|
| `invalid_argument` | 缺参 / 形态非法 / 未声明字段 / **目标不在白名单** / **程序不在白名单** / 日志路径越界 | 改参数再试；白名单类错误会**点名机器或路径** |
| `internal_error` | 连不上目标机、命令无法执行、输出无法解析 | 无法自愈；**细节只在服务端日志**，不回显 |
| `timeout` | 调用被取消或超时 | 可重试；持续超时说明目标机不可达 |
| `rate_limited` | 工具槽位已满 | 退避重试 |
| `result_too_large` | 结果超过返回上限 | 减小 `count` / `limit` 或缩窗口 |

> **错误只有五类，是刻意的**：每一类都对应一种**调用方可以采取的动作**。
> 若把底层错误直接透出（"ssh: handshake failed"），调用方除了重试没有别的办法，而且泄露了主机信息。

### 3.3 输出契约

- 返回**结构化 JSON**（`structuredContent`），同时给一份**等价的文本块**（老客户端可用）。
- 工具标注 `readOnlyHint: true` / `idempotentHint: true`（全部只读、可重试）。
- 超出结果上限 → `result_too_large`，**不是**截断后返回成功（避免调用方把残缺数据当完整结果）。

## 4. 11 个工具逐个契约

### 4.1 不接触机器（2 个）

| 工具 | 入参 | 出参 | 关键约束 |
|---|---|---|---|
| `echo` | `text`（string，**必填**） | 原文回显 | 上限 **4096 字节**，超了 `invalid_argument`；**不接触任何机器** |
| `service_info` | 无 | `{name, version, revision, build_time, environment}` | 用于确认「当前应答的是哪个构建」；`environment` 来自启动配置 |

> 这两个工具的价值在排障分流：**`echo` 也失败 → 问题在服务/认证侧；`echo` 通而诊断工具失败 → 问题在执行侧**。

### 4.2 进程与 CPU（4 个）

| 工具 | 入参 | 出参要点 | 执行命令 |
|---|---|---|---|
| `top_cpu` | `target`(必填)、`count`(默认 10，上限 **100**) | `target/host/count`、`interval_seconds`（实测采样窗）、`processes[]`：`pid` `name` `cpu_percent` `cpu_percent_since_start` `is_java` 等、`note`（全员 0.0 时说明排序已退化为均值） | `top -b -w 512 -n 2 -d 1` + `ps -e -ww -o pid,pcpu,comm` |
| `process_info` | `target`(必填)、`pid`(必填，int) | `pid/user/comm/is_java/command_line/elapsed_seconds/started_at`、`summary{service,heap,gc,port,task_id}`、**`redacted`** | `ps -p <pid> -ww -o pid,user,etimes,args` |
| `top_cpu_thread` | `target`(必填)、`pid`(必填)、`count`(默认 10，上限 **200**) | `threads[]`：`tid`（十进制）**`nid`（十六进制，直接用于 `jstack` 检索）**、`name`、`cpu_percent` | `top -H -b -w 512 -n 2 -d 1 -p <pid>` |
| `thread_stack` | `target`(必填)、`pid`(必填) | `user`、jstack 原文、**`dump_truncated`** | 先 `ps -p <pid> -ww -o pid,user,args` 查属主；**属主 ≠ 登录用户则直接拒绝** |

**四个必须保留的语义细节**：

1. **`cpu_percent` 与 `cpu_percent_since_start` 不可混用**：前者是 1 秒窗口内的瞬时占用（分辨率约 1%），
   后者是进程生命周期均值。前者来自 `top`，后者来自 `ps`。
2. **为什么采样用 `top` 而不用 `ps`**：`ps` 把累计 CPU 时间渲染成**整秒**，在 1 秒窗口上求差只能得到 0% 或 100%+；
   `top` 直接对内核 jiffy 求差，1 秒能分辨约 1%。这是本项目最容易做错的一处。
3. **`nid` 必须是十六进制**：`jstack` 输出里线程标识是 `nid=0x...`，而内核给的是十进制 tid；
   工具同时给两者，调用方才能对齐。
4. **`thread_stack` 不 sudo**：附加 JVM 要求与目标进程同用户，属主不符就报错并说明该用什么用户
   ——**宁可不做，也不把免密 root 放到 HTTP 入口后面**。

**凭据遮蔽（`process_info` 专属）**：

| | 内容 |
|---|---|
| 会被替换成 `***` | 含 `password`/`secret`/`token` 字样的选项值、`*.connector.user` 的值、`sasl.jaas.config` 整块、URI 里 `user:password@` 段 |
| 保留 | 选项名本身、`-Xmx/-Xms`/GC 参数、`-Ddruid.service`、`-Ddruid.port`、`-Duser.timezone`、无凭据的 connectURI、日志目录 |
| `redacted: true` | 表示**发生过替换**，此时 `command_line` **不是完整启动参数**，不能把 `***` 当成真实值 |
| `summary` 不脱敏 | 它的每个字段都由锚定在确切选项名上的模式提取，结构上取不到凭据 |

### 4.3 日志分析（5 个）

五个工具共享一套过滤参数，**都在目标机上执行 `awk`**（`allow_programs` 必须含 `awk`）。

| 工具 | 必填 | 可选过滤/控制 | 出参要点 |
|---|---|---|---|
| `druid_log_count` | `target` `path` | `pattern`(ERE)、`start` `end`(RFC3339)、`bucket`(second/minute/hour)、`limit`(默认 2000，上限 10000) | `buckets[]`：`timestamp` + `count` |
| `druid_log_grep` | `target` `pattern`；`path` 或 `paths` | `start` `end`、`before`/`after`(0–20)、`limit`(默认 20，上限 200)、`max_line_len`(默认 500，上限 2000) | `matches[]`：行号 + 原文 + 上下文 |
| `druid_request_query` | `target`；`path` 或 `paths` | `start` `end`、`data_source`、`query_type`、`query_id`、`remote_addr`、`real_ip`、`identity`、`status`(all/ok/failed)、`min_duration_ms`、`sort_by`(duration/start_time)、`include_sql`、`limit`(上限 200) | `entries[]`：`query_id` `data_source` `query_type` `start_time` `duration_ms` `status` `sql`(可选) |
| `druid_request_stats` | `target` `path` | 同上过滤项 + `group_by`(data_source/query_type/api_key)、`sort_by`(total_ms/count/max_ms/failed) | `groups[]`：`key` `count` `failed` `total_ms` `max_ms` `avg_ms` |
| `druid_kong_access` | `target`；`path` 或 `paths` | `query_id`、`real_ip`、`status`、`start` `end`、`limit`(上限 200) | `rows[]`：`status` `upstream_server` `request_time` `upstream_connect_time` `upstream_header_time` `upstream_response_time` `request_completion` `remote_address` `real_ip` `user_name` |

**时间语义（最容易踩的坑，复刻时必须一致）**：

| 日志类型 | 时间戳位置 | 时区处理 |
|---|---|---|
| 应用日志（`historical.log` 等） | **行首** `YYYY-MM-DDTHH:MM:SS` | **无时区**，按传入偏移的**墙上时间**比较 |
| 请求日志（`request.log`） | 第 7 个 `\|\|` 字段 | **UTC**，传入 `+08:00` 会被换算成 UTC 再比较；输出的 `start_time` 是 UTC |
| 网关访问日志（`access.log`） | 行首带偏移 | **带偏移的本地时间**，按传入偏移比较 |

**`request.log` 解析规则**：字段是 `||` 分隔，但 **SQL 里也含 `||`（字符串拼接）**，
所以**不能从左往右 split**；实现必须按「stats 在行尾」定位，只切前缀。

**三条日志侧的硬约束**：

| 约束 | 作用 |
|---|---|
| `diag.log_roots` 路径白名单（默认 `/home/druid/cluster-data/logs`、`/data1/kong/logs`） | 越界直接 `invalid_argument`；**留空 = 拒绝所有路径** |
| `diag.log_scan_concurrency`（默认 2，**按目标机**） | 防止一批调用同时读多个几百 MB 文件把目标机 IO 打满 |
| `diag.log_scan_timeout`（默认 120s，0 = 继承 `diag.timeout`） | 几 GB 的网关日志用 30s 通用超时会被截断，故单独给预算 |

## 5. 工具的行为标注

| 字段 | 值 | 意义 |
|---|---|---|
| `readOnlyHint` | `true` | 不改目标机状态 |
| `idempotentHint` | `true` | 可安全重试（日志类工具窗口固定时结果一致） |
| `outputMode` | `text` / `structured` | `echo` 用 text；其余用 structured |
| ToolTitle | 可读标题 | 出现在客户端 UI |

## 6. 复刻验收清单（每个工具至少要有）

| # | 用例 | 期望 |
|---|---|---|
| 1 | 正常调用 | 返回结构体 + 文本块，字段齐全 |
| 2 | 缺必填字段 | `invalid_argument` |
| 3 | 传未声明字段 | `invalid_argument`（**严格 schema**） |
| 4 | 超上限的数值参数 | **钳制**到上限（不报错），且断言实际生效值 |
| 5 | 目标不在白名单 | `invalid_argument` 且消息**包含机器名** |
| 6 | 程序不在白名单 | `invalid_argument`（与上一条**可区分**） |
| 7 | 底层执行失败 | `internal_error`，**消息里不含**主机/路径/密钥细节 |
| 8 | 输出超限 | `result_too_large` |
| 9 | 执行器 panic | 不崩进程，返回 `internal_error`（handler 保护） |
| 10 | 日志路径越界 | `invalid_argument` |

> 这 10 条里，**第 3、5、6、7 条是「边界测试」而不是「功能测试」**——
> 它们才是这类项目的真正价值，也是复刻时最常被省掉的部分。
