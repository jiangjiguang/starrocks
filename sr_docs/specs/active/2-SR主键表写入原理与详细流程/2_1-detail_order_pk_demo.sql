-- ============================================================================
-- 主键表演示建表（与明细表 detail_order_dup_demo 结构完全对齐，只换表模型）
--
-- 目的：给「2-SR主键表写入原理与详细流程」提供数据与日志载体。
--      列、分区、桶、副本、索引全部与明细表那张**完全一致**，
--      这样两套日志可以逐项对比，唯一变量就是「表模型」。
--
-- 与明细表的差异（只看这几处）：
--   1) DUPLICATE KEY  →  PRIMARY KEY（唯一约束，后写覆盖）
--   2) 新增 "enable_persistent_index" = "true"（PK 表特有：主键索引持久化）
--   3) PK 列必须 NOT NULL（本表 dt/order_id/city_id 本来就是 NOT NULL）
--   4) 多了 __op（删除标记）与 delvec 的概念，但建表语句里不出现
--
-- 注意：不要用 __op / __row / __op_type 等保留列名（PK 表会直接报错）
-- ============================================================================

-- 库沿用明细表的 demo_db
USE demo_db;

DROP TABLE IF EXISTS detail_order_pk_demo;
CREATE TABLE detail_order_pk_demo (
    -- ── 主键（= 唯一约束 = 排序键）：必须 NOT NULL
    `dt`            date          NOT NULL DEFAULT "1970-01-01" COMMENT "分区日期",
    `order_id`      bigint        NOT NULL DEFAULT "0"          COMMENT "订单ID",
    `city_id`       int           NOT NULL DEFAULT "0"          COMMENT "城市ID",

    -- ── 普通列：与明细表逐列一致，便于对比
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
    `comment`       varchar(512)  NULL     DEFAULT ""           COMMENT "评价文本（明细表建了 GIN，本表不建）",
    `ext_json`      varchar(1024) NULL     DEFAULT ""           COMMENT "扩展字段（建 NGRAMBF 索引）",

    -- ── 二级索引：与明细表保持一致，便于对比「同样索引下 PK 多出的开销」
    INDEX idx_channel (channel) USING BITMAP COMMENT "渠道等值过滤",
    INDEX idx_status (order_status) USING BITMAP COMMENT "订单状态等值过滤",
    INDEX idx_ext_ngram (ext_json) USING NGRAMBF
        ("gram_num" = "3", "bloom_filter_fpp" = "0.05") COMMENT "扩展字段子串搜索"
)
ENGINE = OLAP
PRIMARY KEY(`dt`, `order_id`, `city_id`)
COMMENT "主键表演示：与 detail_order_dup_demo 同构，仅表模型不同"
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

    -- PK 表特有：主键索引是否持久化
    --   true（3.3 默认）：内存 + 磁盘（L1/L2），重启不用重建，内存占用低一些
    --   false：纯内存索引，内存占用高、重启要重建
    "enable_persistent_index" = "true",

    -- 与明细表一致
    "bloom_filter_columns" = "user_id,product_id",
    "dynamic_partition.enable" = "false",
    "dynamic_partition.time_unit" = "DAY",
    "dynamic_partition.time_zone" = "Asia/Shanghai",
    "dynamic_partition.start" = "-30",
    "dynamic_partition.end" = "3",
    "dynamic_partition.prefix" = "p",
    "dynamic_partition.buckets" = "10",
    "fast_schema_evolution" = "true"
);


-- ============================================================================
-- 建完先核对（确认和明细表真的是同构的）
-- ============================================================================
-- SHOW CREATE TABLE demo_db.detail_order_pk_demo;
--   → 重点看 PRIMARY KEY(...) 与 "enable_persistent_index" = "true"
--
-- SHOW TABLETS FROM demo_db.detail_order_pk_demo;
--   → 应有 30 个 tablet × 3 副本 = 90 行；VersionCount 目前是 1（还没灌数据）
--
-- DESC demo_db.detail_order_pk_demo;
--   → 与 detail_order_dup_demo 逐列对比，除模型外应完全一致
