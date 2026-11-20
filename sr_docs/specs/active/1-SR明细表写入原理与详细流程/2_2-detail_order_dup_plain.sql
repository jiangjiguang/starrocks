CREATE TABLE `detail_order_dup_plain` (
  `dt` date NOT NULL DEFAULT "1970-01-01" COMMENT "",
  `order_id` bigint(20) NOT NULL DEFAULT "0" COMMENT "",
  `city_id` int(11) NOT NULL DEFAULT "0" COMMENT "",
  `user_id` bigint(20) NULL DEFAULT "0" COMMENT "",
  `product_id` int(11) NULL DEFAULT "0" COMMENT "",
  `channel` varchar(32) NULL DEFAULT "" COMMENT "",
  `order_status` tinyint(4) NULL DEFAULT "0" COMMENT "",
  `device_type` tinyint(4) NULL DEFAULT "0" COMMENT "",
  `is_paid` boolean NULL DEFAULT "false" COMMENT "",
  `amount` decimal(18, 2) NULL DEFAULT "0.00" COMMENT "",
  `discount` decimal(10, 2) NULL DEFAULT "0.00" COMMENT "",
  `order_time` datetime NULL DEFAULT "1970-01-01 00:00:00" COMMENT "",
  `pay_time` datetime NULL COMMENT "",
  `comment` varchar(512) NULL DEFAULT "" COMMENT "",
  `ext_json` varchar(1024) NULL DEFAULT "" COMMENT ""
) ENGINE=OLAP
DUPLICATE KEY(`dt`, `order_id`, `city_id`)
COMMENT "明细表对照：同构但无二级索引"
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
"fast_schema_evolution" = "true",
"replicated_storage" = "true",
"replication_num" = "3"
);