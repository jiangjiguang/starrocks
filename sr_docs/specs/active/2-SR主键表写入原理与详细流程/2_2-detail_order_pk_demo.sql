CREATE TABLE `detail_order_pk_demo` (
    `dt` date NOT NULL DEFAULT "1970-01-01" COMMENT "分区日期",
    `order_id` bigint(20) NOT NULL DEFAULT "0" COMMENT "订单ID",
    `city_id` int(11) NOT NULL DEFAULT "0" COMMENT "城市ID",
    `user_id` bigint(20) NULL DEFAULT "0" COMMENT "用户ID",
    `product_id` int(11) NULL DEFAULT "0" COMMENT "商品ID",
    `channel` varchar(32) NULL DEFAULT "" COMMENT "渠道（低基数，建 BITMAP 索引）",
    `order_status` tinyint(4) NULL DEFAULT "0" COMMENT "订单状态（低基数，建 BITMAP 索引）",
    `device_type` tinyint(4) NULL DEFAULT "0" COMMENT "设备类型",
    `is_paid` boolean NULL DEFAULT "false" COMMENT "是否已支付",
    `amount` decimal(18, 2) NULL DEFAULT "0.00" COMMENT "订单金额",
    `discount` decimal(10, 2) NULL DEFAULT "0.00" COMMENT "优惠金额",
    `order_time` datetime NULL DEFAULT "1970-01-01 00:00:00" COMMENT "下单时间",
    `pay_time` datetime NULL COMMENT "支付时间（可为空）",
    `comment` varchar(512) NULL DEFAULT "" COMMENT "评价文本（明细表建了 GIN，本表不建）",
    `ext_json` varchar(1024) NULL DEFAULT "" COMMENT "扩展字段（建 NGRAMBF 索引）",
    INDEX idx_channel (`channel`) USING BITMAP COMMENT '渠道等值过滤',
    INDEX idx_status (`order_status`) USING BITMAP COMMENT '订单状态等值过滤',
    INDEX idx_ext_ngram (`ext_json`) USING NGRAMBF("bloom_filter_fpp" = "0.05", "case_sensitive" = "true", "gram_num" = "3") COMMENT '扩展字段子串搜索'
) ENGINE=OLAP
PRIMARY KEY(`dt`, `order_id`, `city_id`)
COMMENT "主键表演示：与 detail_order_dup_demo 同构，仅表模型不同"
PARTITION BY RANGE(`dt`)
(PARTITION p20261114 VALUES [("2026-11-14"), ("2026-11-15")),
PARTITION p20261115 VALUES [("2026-11-15"), ("2026-11-16")),
PARTITION p20261116 VALUES [("2026-11-16"), ("2026-11-17")))
DISTRIBUTED BY HASH(`order_id`) BUCKETS 10
PROPERTIES (
"bloom_filter_columns" = "product_id, user_id",
"compression" = "ZSTD",
"dynamic_partition.buckets" = "10",
"dynamic_partition.enable" = "false",
"dynamic_partition.end" = "3",
"dynamic_partition.history_partition_num" = "0",
"dynamic_partition.prefix" = "p",
"dynamic_partition.start" = "-30",
"dynamic_partition.time_unit" = "DAY",
"dynamic_partition.time_zone" = "Asia/Shanghai",
"enable_persistent_index" = "true",
"fast_schema_evolution" = "true",
"replicated_storage" = "true",
"replication_num" = "3"
);