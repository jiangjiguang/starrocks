-- ============================================================================
-- SR 明细表（Duplicate Key）演示建表
-- 版本基线：StarRocks 3.3.6（本仓 release-3.3.6）
-- 用途：配合 1-sr_write_requirement.md，覆盖「存储结构 / 写入流程 / 执行计划 /
--       资源限制 / 索引」五个主题，可用 Stream Load 直接灌数据。
--
-- 设计取舍（逐条都对应需求里的一章）：
--   1) 存储结构：3 分区 × 10 桶 × 3 副本 = 90 个 tablet（每台 BE 各 30 个），
--                便于数清楚「partition → tablet → rowset → segment → page」这条链
--   2) 写入流程：列类型覆盖 date/datetime/int/bigint/decimal/varchar/boolean
--                能在一个 segment 里看到多种 page 编码
--   3) 执行计划：3 个分区，profile 里能看到 OlapTableSink 的 IndexChannel/
--                NodeChannel 分发，以及 tablet 数 = 分区 × 桶 × 副本
--   4) 资源限制：memtable 按 tablet 累积（90 个 tablet 各一份），
--                便于观察 write buffer / flush / compaction 的关系
--   5) 索引：一张表挂 BITMAP + NGRAMBF（GIN 倒排已预留但默认注释掉，
--            因为需要改集群配置；见头部坑 3/坑 4），
--            另有同构无索引表做写入放大对照（见文件后半部分）
--
-- 三张表构成两组「单变量对照」，用来拿出实测结论而不是只讲道理：
--   A 组（索引的影响）：detail_order_dup_demo（10 桶 + 全套索引）
--                    vs detail_order_dup_plain（10 桶 + 无二级索引）
--   B 组（桶数的影响）：detail_order_dup_demo（10 桶 + 全套索引）
--                    vs detail_order_dup_b6  （6 桶 + 全套索引，见文件末尾，可选）
--   注意：同一组内只变一个变量，否则结论会被质疑。
--
-- ⚠️ 3.3.6 语法提醒（下面两个坑，网上多数教程都不适用）：
--
--   坑 1：倒排索引的 DDL 关键字是 **USING GIN**，不是 USING INVERTED。
--     依据：StarRocks.g4 indexType 规则为 `USING (BITMAP | GIN | NGRAMBF)`，
--           IndexDef.IndexType 枚举只有 BITMAP / GIN / NGRAMBF。
--
--   坑 2：表定义里的行内索引，属性列表**不带 PROPERTIES 关键字**，直接写括号。
--     依据：indexDesc 规则为
--           `INDEX name identifierList (indexType propertyList?)? comment?`
--           propertyList 规则为 `'(' property (',' property)* ')'`
--           —— propertyList 内部不含 PROPERTIES 关键字。
--     所以是：  INDEX idx (col) USING GIN ("parser" = "english") COMMENT "..."
--     不是：    INDEX idx (col) USING GIN PROPERTIES("parser" = "english")
--     写成后者会报：Unexpected input 'PROPERTIES', the most similar input is {',', ')'}
--     注意 PROPERTIES 关键字只在语句级（CREATE TABLE 末尾的表属性）才有。
--
--   【以下两条是本 demo 默认不启用 GIN 的原因，保留备查；要启用时按注释操作】
--
--   坑 3：GIN 倒排索引默认被禁用，必须先在 FE 打开实验开关（mutable，动态生效）：
--     ADMIN SET FRONTEND CONFIG ("enable_experimental_gin" = "true");
--     否则报：The inverted index is disabled, enable it by setting FE config
--             `enable_experimental_gin` to true
--
--   坑 4：GIN 不支持 replicated storage 模式，而它默认是开的
--     （Config.enable_replicated_storage_as_default_engine = true）。
--     所以建表属性必须显式写 "replicated_storage" = "false"，
--     否则报：GIN does not support replicated mode
--
--   坑 5：GIN 的适用面比想象中窄，FE 侧校验（InvertedIndexUtil.checkInvertedIndexValid）：
--     · 只能建在 DUPLICATE KEY 表上（主键表/聚合表不行）
--     · 只能建在 CHAR / VARCHAR 列上
--     · 不支持存算分离（shared data）模式
--     · 只支持 clucene 实现（imp_lib 只能写 clucene）
--     · parser 只支持 none / standard / english / chinese
-- ============================================================================

CREATE DATABASE IF NOT EXISTS demo_db;

USE demo_db;


-- ----------------------------------------------------------------------------
-- 主表：带全套索引（用于观察索引对写入放大 / compaction 的影响）
-- ----------------------------------------------------------------------------
DROP TABLE IF EXISTS detail_order_dup_demo;
CREATE TABLE detail_order_dup_demo (
    -- ── 排序键（DUPLICATE KEY）：必须是前 3 列，且决定 segment 内的物理有序性
    `dt`            date          NOT NULL DEFAULT "1970-01-01" COMMENT "分区日期",
    `order_id`      bigint        NOT NULL DEFAULT "0"          COMMENT "订单ID",
    `city_id`       int           NOT NULL DEFAULT "0"          COMMENT "城市ID",

    -- ── 普通列：类型刻意分散，便于观察不同类型的 page 编码
    `user_id`       bigint        NULL     DEFAULT "0"          COMMENT "用户ID",
    `product_id`    int           NULL     DEFAULT "0"          COMMENT "商品ID",
    `channel`       varchar(32)   NULL     DEFAULT ""           COMMENT "渠道（低基数，建 BITMAP 索引）",
    `order_status`  tinyint       NULL     DEFAULT "0"          COMMENT "订单状态（低基数，建 BITMAP 索引）",
    `device_type`   tinyint       NULL     DEFAULT "0"          COMMENT "设备类型",
    `is_paid`       boolean       NULL     DEFAULT "false"      COMMENT "是否已支付",
    `amount`        decimal(18, 2) NULL    DEFAULT "0.00"       COMMENT "订单金额",
    `discount`      decimal(10, 2) NULL    DEFAULT "0.00"       COMMENT "优惠金额",
    `order_time`    datetime      NULL     DEFAULT "1970-01-01 00:00:00" COMMENT "下单时间",
    `pay_time`      datetime      NULL     DEFAULT NULL          COMMENT "支付时间（可为空）",
    `comment`       varchar(512)  NULL     DEFAULT ""           COMMENT "评价文本（建 GIN 倒排索引）",
    `ext_json`      varchar(1024) NULL     DEFAULT ""           COMMENT "扩展字段（建 NGRAMBF 索引）",

    -- ── 索引一：BITMAP（低基数等值过滤；每个 segment 一份，写时生成）
    INDEX idx_channel (channel) USING BITMAP COMMENT "渠道等值过滤",
    INDEX idx_status (order_status) USING BITMAP COMMENT "订单状态等值过滤",

    -- ── 索引二：GIN 倒排（本 demo **默认不启用**，原因见文件头部坑 3/坑 4）
    --    不改集群配置即可建表；需要验证时取消下面两行注释，
    --    并先执行：ADMIN SET FRONTEND CONFIG ("enable_experimental_gin" = "true");
    --    同时把 PROPERTIES 里的 replicated_storage 设为 false。
    -- INDEX idx_comment (comment) USING GIN
    --     ("parser" = "english") COMMENT "评价全文检索",

    -- ── 索引三：NGRAMBF（按 n-gram 建 bloom，支持子串匹配；每 page 一份）
    INDEX idx_ext_ngram (ext_json) USING NGRAMBF
        ("gram_num" = "3", "bloom_filter_fpp" = "0.05") COMMENT "扩展字段子串搜索"
)
ENGINE = OLAP
DUPLICATE KEY(`dt`, `order_id`, `city_id`)
COMMENT "明细表（Duplicate Key）演示：Stream Load 写入链路与索引写入放大"
-- 显式分区：3 个，便于精确控制 tablet 数（3 分区 × 10 桶 × 3 副本 = 90 个 tablet）
-- 正式环境建议改用 dynamic partition，见下方注释
PARTITION BY RANGE(`dt`)
(
    PARTITION p20261114 VALUES [("2026-11-14"), ("2026-11-15")),
    PARTITION p20261115 VALUES [("2026-11-15"), ("2026-11-16")),
    PARTITION p20261116 VALUES [("2026-11-16"), ("2026-11-17"))
)
-- 分桶：用 order_id（高基数、且不是分区列）
-- 反例提醒：仓库里的 2-demo.sql 用 HASH(dt, city_id) —— dt 在同一分区内恒定，
--          等于只按 city_id 分桶；city_id 基数低且默认值 0，会造成严重倾斜。
DISTRIBUTED BY HASH(`order_id`) BUCKETS 10
PROPERTIES (
    -- ── 副本：3 BE 集群用 3（每个 tablet 在 3 台 BE 上各一份；
    --    StarRocks 不允许同一 tablet 的两个副本落在同一台 BE）
    --    多副本写入时 OlapTableSink 会给「每个 replica 所在的 BE」各建一条
    --    NodeChannel 通道，全部写完才提交事务；publish 阶段按 quorum 判定
    --    （3 副本默认 quorum=2，即 2 份成功即可见，允许 1 台 BE 慢或挂）
    "replication_num" = "3",
    -- ── replicated_storage：保持默认 true（贴近生产）。
    --    仅在启用 GIN 倒排索引时必须改成 false（GIN 不支持 replicated mode），
    --    见文件头部「坑 4」。本 demo 不启用 GIN，故不改。
    -- "replicated_storage" = "false",

    -- ── 压缩：ZSTD 压缩比高、CPU 开销略大；写放大对比时可换成 LZ4 观察差异
    "compression" = "ZSTD",

    -- ── Bloom Filter：给「非前缀的高基数列」用，避免全表扫描点查
    --   注意别给 order_id 加：它已在排序键里，前缀索引已经能定位
    "bloom_filter_columns" = "user_id,product_id",

    -- ── 动态分区：demo 先关闭，避免 30 天历史分区把 tablet 数放大到 900（30×10×3）
    --   生产建议打开：把下面的 false 改成 true（end 建议 3，start 按保留期）
    "dynamic_partition.enable" = "false",
    "dynamic_partition.time_unit" = "DAY",
    "dynamic_partition.time_zone" = "Asia/Shanghai",
    "dynamic_partition.start" = "-30",
    "dynamic_partition.end" = "3",
    "dynamic_partition.prefix" = "p",
    "dynamic_partition.buckets" = "10",

    -- ── 快速 schema 变更：加列不再触发全量 rewrite
    "fast_schema_evolution" = "true"
);


-- ----------------------------------------------------------------------------
-- 对照表：与主表同构，但**不带任何索引**
-- 用途：同样的数据分别写入两张表，对比
--   · segment 文件总大小（倒排索引会明显撑大 segment）
--   · compaction 次数与耗时（索引越多，compaction 越重）
--   · 支持到的查询形态（无索引时只能靠 zonemap/前缀索引）
-- ----------------------------------------------------------------------------
DROP TABLE IF EXISTS detail_order_dup_plain;
CREATE TABLE detail_order_dup_plain (
    `dt`            date          NOT NULL DEFAULT "1970-01-01",
    `order_id`      bigint        NOT NULL DEFAULT "0",
    `city_id`       int           NOT NULL DEFAULT "0",
    `user_id`       bigint        NULL     DEFAULT "0",
    `product_id`    int           NULL     DEFAULT "0",
    `channel`       varchar(32)   NULL     DEFAULT "",
    `order_status`  tinyint       NULL     DEFAULT "0",
    `device_type`   tinyint       NULL     DEFAULT "0",
    `is_paid`       boolean       NULL     DEFAULT "false",
    `amount`        decimal(18, 2) NULL    DEFAULT "0.00",
    `discount`      decimal(10, 2) NULL    DEFAULT "0.00",
    `order_time`    datetime      NULL     DEFAULT "1970-01-01 00:00:00",
    `pay_time`      datetime      NULL     DEFAULT NULL,
    `comment`       varchar(512)  NULL     DEFAULT "",
    `ext_json`      varchar(1024) NULL     DEFAULT ""
)
ENGINE = OLAP
DUPLICATE KEY(`dt`, `order_id`, `city_id`)
COMMENT "明细表对照：同构但无二级索引"
PARTITION BY RANGE(`dt`)
(
    PARTITION p20261114 VALUES [("2026-11-14"), ("2026-11-15")),
    PARTITION p20261115 VALUES [("2026-11-15"), ("2026-11-16")),
    PARTITION p20261116 VALUES [("2026-11-16"), ("2026-11-17"))
)
DISTRIBUTED BY HASH(`order_id`) BUCKETS 10
PROPERTIES (
    "replication_num" = "3",
    -- "replicated_storage" = "false",   -- 仅启用 GIN 时需要
    "compression" = "ZSTD",
    "bloom_filter_columns" = "user_id,product_id",   -- 保留 bloom，删掉全部二级索引
    "dynamic_partition.enable" = "false",
    "dynamic_partition.time_unit" = "DAY",
    "dynamic_partition.time_zone" = "Asia/Shanghai",
    "dynamic_partition.start" = "-30",
    "dynamic_partition.end" = "3",
    "dynamic_partition.prefix" = "p",
    "dynamic_partition.buckets" = "10"
);


-- ----------------------------------------------------------------------------
-- 【可选】桶数对照组：与主表完全同构、同索引，**只有桶数从 10 变 6**
-- 用途：证明「桶过多 → 单 tablet 数据量小 → segment 小而多 → compaction 更频繁」
--
-- 对照组设计（务必遵守，否则结论不成立）：
--   · 只变一个变量：主表 10 桶 vs 本表 6 桶，索引与数据完全相同
--   · 同一份 CSV、同样的并发与 label 次数、各跑 3 次取中位数
--   · 灌完等 30~60 分钟，让 compaction 自然触发一轮再取数
--
-- 预期（可先用道理写进文档，再用数据校准）：
--   6 桶  → 每台 BE 18 个 tablet，单 tablet 数据量大 → segment 大而少
--   10 桶 → 每台 BE 30 个 tablet，单 tablet 数据量小 40% → segment 小而多
--          → 每个 segment 的元数据（Footer/OrdinalIndex/ShortKeyIndex）占比上升
--          → compaction score 更早达阈值 → 触发更频繁、单次更轻
--          → 读+重写的总写放大上升
-- 不想做这组实验就整段删掉，不影响主表。
-- ----------------------------------------------------------------------------
DROP TABLE IF EXISTS detail_order_dup_b6;
CREATE TABLE detail_order_dup_b6 (
    `dt`            date          NOT NULL DEFAULT "1970-01-01",
    `order_id`      bigint        NOT NULL DEFAULT "0",
    `city_id`       int           NOT NULL DEFAULT "0",
    `user_id`       bigint        NULL     DEFAULT "0",
    `product_id`    int           NULL     DEFAULT "0",
    `channel`       varchar(32)   NULL     DEFAULT "",
    `order_status`  tinyint       NULL     DEFAULT "0",
    `device_type`   tinyint       NULL     DEFAULT "0",
    `is_paid`       boolean       NULL     DEFAULT "false",
    `amount`        decimal(18, 2) NULL    DEFAULT "0.00",
    `discount`      decimal(10, 2) NULL    DEFAULT "0.00",
    `order_time`    datetime      NULL     DEFAULT "1970-01-01 00:00:00",
    `pay_time`      datetime      NULL     DEFAULT NULL,
    `comment`       varchar(512)  NULL     DEFAULT "",
    `ext_json`      varchar(1024) NULL     DEFAULT "",
    INDEX idx_channel (channel) USING BITMAP,
    INDEX idx_status (order_status) USING BITMAP,
    -- INDEX idx_comment (comment) USING GIN ("parser" = "english"),   -- 需开 FE 开关 + replicated_storage=false
    INDEX idx_ext_ngram (ext_json) USING NGRAMBF
        ("gram_num" = "3", "bloom_filter_fpp" = "0.05")
)
ENGINE = OLAP
DUPLICATE KEY(`dt`, `order_id`, `city_id`)
COMMENT "桶数对照组：6 桶 + 全套索引（与 detail_order_dup_demo 仅桶数不同）"
PARTITION BY RANGE(`dt`)
(
    PARTITION p20261114 VALUES [("2026-11-14"), ("2026-11-15")),
    PARTITION p20261115 VALUES [("2026-11-15"), ("2026-11-16")),
    PARTITION p20261116 VALUES [("2026-11-16"), ("2026-11-17"))
)
DISTRIBUTED BY HASH(`order_id`) BUCKETS 6
PROPERTIES (
    "replication_num" = "3",
    -- "replicated_storage" = "false",   -- 仅启用 GIN 时需要
    "compression" = "ZSTD",
    "bloom_filter_columns" = "user_id,product_id",
    "dynamic_partition.enable" = "false",
    "dynamic_partition.time_unit" = "DAY",
    "dynamic_partition.time_zone" = "Asia/Shanghai",
    "dynamic_partition.start" = "-30",
    "dynamic_partition.end" = "3",
    "dynamic_partition.prefix" = "p",
    "dynamic_partition.buckets" = "6",
    "fast_schema_evolution" = "true"
);


-- ============================================================================
-- 建完就核对这几条（对应需求里的「存储结构」「索引」两章）
-- ============================================================================

-- 1) 看表结构与最终索引（确认 USING GIN 是否被正确接受）
-- SHOW CREATE TABLE detail_order_dup_demo;

-- 2) 看索引清单（Bitmap/BloomFilter/GIN/NGRAMBF 各自的列）
-- SHOW INDEX FROM detail_order_dup_demo;

-- 3) 数 tablet：3 分区 × 10 桶 × 3 副本 = 90（每台 BE 30 个）
-- SHOW TABLETS FROM detail_order_dup_demo;
-- SELECT COUNT(*) FROM information_schema.tables_config WHERE TABLE_SCHEMA='demo_db';

-- 4) 看副本分布（确认打散到几台 BE）
-- ADMIN SHOW REPLICA DISTRIBUTION FROM detail_order_dup_demo;

-- 5) 确认前缀索引覆盖了哪几列（前 36 字节、最多 3 列）
--    dt(date,3) + order_id(bigint,8) + city_id(int,4) = 15 字节 → 三列全进前缀索引
-- SHOW PROC '/dbs/demo_db/tables';

-- 6) 索引是否被查询命中（EXPLAIN 里看 BitmapIndexFilter / pred 下推）
-- EXPLAIN SELECT count(*) FROM detail_order_dup_demo WHERE channel = 'app' AND order_status = 1;
-- -- 下面两条需要先启用 GIN 倒排索引
-- -- EXPLAIN SELECT * FROM detail_order_dup_demo WHERE comment MATCH_ANY '"refund"';
-- EXPLAIN SELECT * FROM detail_order_dup_demo WHERE ext_json LIKE '%refund%';


-- ============================================================================
-- Stream Load 示例（数据文件名与字段顺序必须与建表列顺序一致）
-- ============================================================================
-- cat > /tmp/order_demo.csv <<'EOF'
-- 2026-11-16,1001,10,2001,3001,app,1,2,true,99.50,5.00,2026-11-16 10:00:00,2026-11-16 10:01:00,ok refund,{"src":"app"}
-- 2026-11-16,1002,11,2002,3002,h5,0,1,false,20.00,0.00,2026-11-16 10:02:00,,slow,{"src":"h5"}
-- 2026-11-16,1001,10,2001,3001,app,1,2,true,99.50,5.00,2026-11-16 10:00:00,2026-11-16 10:01:00,ok refund,{"src":"app"}
-- EOF
--
-- curl --location-trusted -u <user>:<password> \
--   -H "label: dup_demo_$(date +%s)" \
--   -H "format: csv" -H "column_separator: ," \
--   -H "columns: dt,order_id,city_id,user_id,product_id,channel,order_status,device_type,is_paid,amount,discount,order_time,pay_time,comment,ext_json" \
--   -H "strict_mode: false" -H "max_filter_ratio: 0.1" \
--   -T /tmp/order_demo.csv \
--   http://<fe_host>:<http_port>/api/demo_db/detail_order_dup_demo/_stream_load
--
-- 说明：上面第 1 行与第 3 行完全相同 —— 明细表没有唯一约束，
--      两行都会被保留（这正是 Duplicate Key 与 Primary Key 的本质差别），
--      可以在文档里用这个现象讲「明细表为什么必须靠业务侧主键去重」。


-- ============================================================================
-- 桶数对照实验：怎么取数（这是「桶过多 → 小文件/频繁 compaction」的证据来源）
-- ============================================================================
-- 前置：三张表用同一份 CSV、同样并发、各跑 3 次，灌完静置 30~60 分钟再取数。

-- ① 单 tablet 平均数据量（最直接的「桶多则 tablet 小」证据）
-- SELECT table_name,
--        COUNT(*)              AS tablet_num,
--        SUM(DATA_SIZE)        AS total_bytes,
--        SUM(DATA_SIZE)/COUNT(*) AS avg_bytes_per_tablet
-- FROM information_schema.tablets
-- WHERE table_schema = 'demo_db'
-- GROUP BY table_name;
--
--   预期：tablet_num  10桶:90 / 6桶:54
--         avg_bytes_per_tablet  10 桶约是 6 桶的 0.6 倍

-- ② segment 文件数与大小（「小文件」的直接证据，要在 BE 上数）
--    每个 tablet 目录下是 <rowset_id>_<segid>.dat，外加 meta/rssid 等
-- for t in $(cat tablet_ids.txt); do
--   d=$(find /path/to/storage_root/data -maxdepth 2 -type d -name "$t")
--   echo "$t $(find $d -name '*.dat' | wc -l) $(du -sk $d | cut -f1)"
-- done | awk '{n+=$2; s+=$3} END {print "segments="n, "total_kb="s, "avg_seg_kb="s/n}'
--
--   预期：总数据量相同时，10 桶的 segment 数更多、平均每个更小

-- ③ compaction 触发情况（三种取数方式，任选）
--   a) FE 视角：看全集群 compaction 任务
--      SHOW PROC '/compactions';
--   b) BE 指标：/metrics 里搜 compaction（注意是 BE 的 8040 端口，不是 FE）
--      curl -s http://<be_host>:8040/metrics | grep -i compaction
--      关注 compaction_bytes_total / compaction_deltas_total / compaction_score
--   c) BE 日志：直接数一遍
--      grep -c "compaction" be.INFO
--      grep "compaction finish" be.INFO | tail -5
--
--   预期：10 桶的累计 compaction 次数与 bytes 都高于 6 桶（写放大更大）

-- ④ 导入耗时与写入侧开销（对照「资源限制」章）
--   每次 Stream Load 的返回体里看 WriteDataTime / CommitAndPublishTime
--   FE 日志里同一 label 的 publish 耗时
--
--   预期：10 桶的 flush 次数更多（每个 tablet 一份 memtable），
--         小数据量下 flush 更碎，导入总耗时可能反而略高

-- ⑤ 结论怎么写才站得住
--   不要写「桶越多越差」，要写清边界条件：
--     · 桶数 ↑ → 单 tablet 数据量 ↓ → segment 小而多 → compaction 更频繁、写放大 ↑
--     · 但并发度 ↑、单 tablet 热点 ↓
--     · 因此桶数的正确取法是「让单 tablet 落在 1~10 GB」，而不是越少越好
