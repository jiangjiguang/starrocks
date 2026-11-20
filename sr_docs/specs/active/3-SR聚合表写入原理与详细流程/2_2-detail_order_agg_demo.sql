CREATE TABLE `detail_order_agg_demo` (
     `dt` date NOT NULL COMMENT "分区日期",
     `order_id` bigint(20) NOT NULL COMMENT "订单ID",
     `city_id` int(11) NOT NULL COMMENT "城市ID",
     `user_id` bigint(20) REPLACE NULL DEFAULT "0" COMMENT "用户ID",
     `product_id` int(11) REPLACE NULL DEFAULT "0" COMMENT "商品ID",
     `channel` varchar(32) REPLACE NULL DEFAULT "" COMMENT "渠道",
     `order_status` tinyint(4) REPLACE NULL DEFAULT "0" COMMENT "订单状态",
     `device_type` tinyint(4) REPLACE NULL DEFAULT "0" COMMENT "设备类型",
     `is_paid` boolean REPLACE NULL DEFAULT "false" COMMENT "是否已支付",
     `amount` decimal(38, 2) SUM NULL DEFAULT "0.00" COMMENT "订单金额",
     `discount` decimal(38, 2) SUM NULL DEFAULT "0.00" COMMENT "优惠金额",
     `order_time` datetime REPLACE NULL DEFAULT "1970-01-01 00:00:00" COMMENT "下单时间",
     `pay_time` datetime REPLACE NULL COMMENT "支付时间",
     `comment` varchar(512) REPLACE NULL DEFAULT "" COMMENT "评价文本",
     `ext_json` varchar(1024) REPLACE NULL DEFAULT "" COMMENT "扩展字段"
) ENGINE=OLAP
AGGREGATE KEY(`dt`, `order_id`, `city_id`)
COMMENT "聚合表演示：与 detail_order_dup_demo 同列同分区，仅表模型与聚合函数不同"
PARTITION BY RANGE(`dt`)
(PARTITION p20261114 VALUES [("2026-11-14"), ("2026-11-15")),
PARTITION p20261115 VALUES [("2026-11-15"), ("2026-11-16")),
PARTITION p20261116 VALUES [("2026-11-16"), ("2026-11-17")))
DISTRIBUTED BY HASH(`order_id`) BUCKETS 10
PROPERTIES (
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