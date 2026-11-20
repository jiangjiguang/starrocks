-- ============================================================================
-- 聚合表演示建表（与明细表/主键表同构：同列、同分区、同桶、同副本）
--
-- 目的：给「3-SR聚合表写入原理与详细流程」提供数据与日志载体。
--      与 detail_order_dup_demo / detail_order_pk_demo 逐列对齐，
--      唯一变量是「表模型 + 聚合函数」。
--
-- ★ 聚合表与另外两张表最大的不同：
--   1) key 列 = 聚合维度（本表 dt/order_id/city_id）
--   2) value 列必须带聚合函数，写入时按函数合并，而不是追加/覆盖
--      · REPLACE            → 后写覆盖前值（类似主键表的覆盖）
--      · SUM                → 累加（这是聚合表独有的语义）
--      · REPLACE_IF_NOT_NULL→ 非 NULL 才覆盖（最易踩坑的一个）
--   3) 二级索引限制更严（见文件末尾 §索引限制说明）
-- ============================================================================

USE demo_db;

DROP TABLE IF EXISTS detail_order_agg_demo;
CREATE TABLE detail_order_agg_demo (
    -- ── 聚合维度（key 列，不能带聚合函数）
    `dt`            date          NOT NULL COMMENT "分区日期",
    `order_id`      bigint        NOT NULL COMMENT "订单ID",
    `city_id`       int           NOT NULL COMMENT "城市ID",

    -- ── 聚合列（value 列，必须带聚合函数）
    -- ★ 语法顺序：列名 类型 [KEY] [聚合函数] [NULL|NOT NULL] [DEFAULT] [COMMENT]
    --   聚合函数必须放在「类型之后、NULL/DEFAULT/COMMENT 之前」，
    --   否则会报：Unexpected input 'REPLACE', the most similar input is {',', ')'}
    `user_id`       bigint        REPLACE NULL DEFAULT "0"                       COMMENT "用户ID",
    `product_id`    int           REPLACE NULL DEFAULT "0"                       COMMENT "商品ID",
    `channel`       varchar(32)   REPLACE NULL DEFAULT ""                        COMMENT "渠道",
    `order_status`  tinyint       REPLACE NULL DEFAULT "0"                       COMMENT "订单状态",
    `device_type`   tinyint       REPLACE NULL DEFAULT "0"                       COMMENT "设备类型",
    `is_paid`       boolean       REPLACE NULL DEFAULT "false"                   COMMENT "是否已支付",
    -- ★ 关键对比点：这两列用 SUM，重复灌同一批数据会翻倍
    `amount`        decimal(18, 2) SUM   NULL DEFAULT "0.00"                     COMMENT "订单金额",
    `discount`      decimal(10, 2) SUM   NULL DEFAULT "0.00"                     COMMENT "优惠金额",
    `order_time`    datetime      REPLACE NULL DEFAULT "1970-01-01 00:00:00"     COMMENT "下单时间",
    `pay_time`      datetime      REPLACE NULL DEFAULT NULL                      COMMENT "支付时间",
    `comment`       varchar(512)  REPLACE NULL DEFAULT ""                        COMMENT "评价文本",
    `ext_json`      varchar(1024) REPLACE NULL DEFAULT ""                        COMMENT "扩展字段"
)
ENGINE = OLAP
AGGREGATE KEY(`dt`, `order_id`, `city_id`)
COMMENT "聚合表演示：与 detail_order_dup_demo 同列同分区，仅表模型与聚合函数不同"
PARTITION BY RANGE(`dt`)
(
    PARTITION p20261114 VALUES [("2026-11-14"), ("2026-11-15")),
    PARTITION p20261115 VALUES [("2026-11-15"), ("2026-11-16")),
    PARTITION p20261116 VALUES [("2026-11-16"), ("2026-11-17"))
)
DISTRIBUTED BY HASH(`order_id`) BUCKETS 10
PROPERTIES (
    "replication_num" = "3",
    "compression" = "ZSTD",

    -- ★ 注意：本表**没有建任何二级索引**
    --   BITMAP / NGRAMBF / Bloom 在 AGG 表上都只能建在 key 列，
    --   而我们的 key 是 dt/order_id/city_id（建了也没意义），详见文末说明。

    "dynamic_partition.enable" = "false",
    "dynamic_partition.time_unit" = "DAY",
    "dynamic_partition.time_zone" = "Asia/Shanghai",
    "dynamic_partition.start" = "-30",
    "dynamic_partition.end" = "3",
    "dynamic_partition.prefix" = "p",
    "dynamic_partition.buckets" = "10",
    "fast_schema_evolution" = "true"
);

-- 说明：明细表/主键表用的 BITMAP(channel/order_status)、NGRAMBF(ext_json)、
--      Bloom(user_id/product_id) 在本表上**全部无法创建**（它们都是 value 列），
--      原因见下面「索引限制说明」。


-- ============================================================================
-- 语法坑（本次实际踩到）
-- ============================================================================
-- SR 的列定义语法顺序（StarRocks.g4:385 columnDesc）：
--     identifier type charsetName? KEY? aggDesc? (NULL | NOT NULL)? defaultDesc? comment?
--
-- 也就是：
--     `amount` decimal(18,2) SUM NULL DEFAULT "0.00" COMMENT "订单金额"     ✅
--     `amount` decimal(18,2) NULL DEFAULT "0.00" COMMENT "订单金额" SUM     ❌
--
-- 后者会报：ERROR 1064 ... Unexpected input 'REPLACE', the most similar input is {',', ')'}


-- ============================================================================
-- 索引限制说明（实测前先看，避免建表报错）
-- ============================================================================
-- ① BITMAP 索引（IndexDef.checkColumn）
--    规则：AGG / UNIQUE 表**只能建在 key 列**；DUP / PRIMARY 表任意列。
--    本表的 channel / order_status 是 value 列 → 建 BITMAP 会报：
--      "BITMAP index only used in columns of DUP_KEYS/PRIMARY_KEYS table
--       or key columns of UNIQUE_KEYS/AGG_KEYS table"
--
-- ② NGRAMBF 索引（BloomFilterIndexUtil.checkNgramBloomFilterIndexValid）
--    规则：key 列 || PRIMARY 表 || 该列聚合函数为 NONE。
--    本表 ext_json 是 REPLACE 的 value 列 → 建 NGRAMBF 会报：
--      "Ngram Bloom filter index only used in columns of DUP_KEYS/PRIMARY table
--       or key columns of UNIQUE_KEYS/AGG_KEYS table"
--
-- ③ Bloom Filter（列属性 bloom_filter_columns）
--    规则（PropertyAnalyzer.java:756）：
--      if (!(column.isKey() || isPrimaryKey || aggType == AggregateType.NONE))
--          throw "Bloom filter index only used in columns of DUP_KEYS/PRIMARY table
--                 or key columns of UNIQUE_KEYS/AGG_KEYS table"
--    源码注释还写明了原因：
--      “Although the implementation supports bloom filter for replace non-key column,
--       for simplicity and unity, we don't expose that to user.”
--    也就是说：BE 实现上其实支持 REPLACE 非 key 列的 bloom，但**故意不开放**。
--
-- 结论：AGG 表的二级索引**只能建在 key 列**。
--      本表 key = dt(date) / order_id(bigint) / city_id(int)，
--      在这三列上建 bitmap/bloom/ngrambf 没有实际收益（order_id 已在前缀索引里），
--      所以最终**一个二级索引都没建**——这本身就是一个可写进文档的对比结论。
--
-- ④ 想测“聚合表也能有 bitmap”怎么办？
--    把 channel 放进 key 列即可（AGGREGATE KEY(dt, order_id, city_id, channel)），
--    但那会**改变聚合粒度**（每个 channel 一行），不再是同构实验。
--    所以本次不这么做，把“索引受限”本身作为一个结论记录。


-- ============================================================================
-- 建完先核对
-- ============================================================================
-- SHOW CREATE TABLE demo_db.detail_order_agg_demo;
--   → 重点看：AGGREGATE KEY(...)、SUM/REPLACE 是否落上、
--     以及 PROPERTIES 里**没有** bloom_filter_columns（本表无二级索引）
--
-- DESC demo_db.detail_order_agg_demo;
--   → 与 detail_order_dup_demo / detail_order_pk_demo 逐列对比
--
-- SHOW TABLETS FROM demo_db.detail_order_agg_demo;
--   → 应有 30 个 tablet × 3 副本 = 90 行，VersionCount 初始为 0/1


-- ============================================================================
-- 灌数据后的预期（用来验证聚合语义，与另两张表形成对照）
-- ============================================================================
-- 同一批 1 万行灌 20 轮：
--   明细表：行数 1,010 → 201,010      （全部保留）
--   主键表：行数 0 → 10,000           （覆盖，不增长）
--   聚合表：行数 0 → 10,000           （按 key 聚合，不增长）
--           amount / discount 会 ×20  （SUM 累加）
--           其余 REPLACE 列保持第 20 轮的值
--           由于没有任何二级索引，写入的索引构建开销比明细表/主键表都低
--
-- 验证 SQL：
--   SELECT COUNT(*) FROM demo_db.detail_order_agg_demo;
--   SELECT SUM(amount) FROM demo_db.detail_order_agg_demo;
--   -- 与单轮的 SUM(amount) 对比，应约等于 20 倍
