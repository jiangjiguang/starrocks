# 结果报告
- 当新增分区后
  - metastore_cache_ttl_sec内，metastore_cache_refresh_interval_sec外
- 第一次查询时没有数据的，第二次之后才有
- 在 metastore_cache_refresh_interval_sec 时间内查询 始终没有数据
- 在 metastore_cache_ttl_sec时间内，第一次查询时没有数据的，第二次之后才有
- 在 metastore_cache_ttl_sec时间外，第一次查就有数据

# 步骤1 关闭周期刷新
- enable_background_refresh_connector_metadata 为false
- 重启fe
# 步骤2 创建catalog
- catalog1
```
CREATE EXTERNAL CATALOG `hive_catalog_hms_test02`
PROPERTIES (
  "hive.metastore.type"  =  "hive",
  "hive.metastore.uris"  =  "thrift://xxxxxxxx:xxxx",
  "type"  =  "hive",
  "metastore_cache_refresh_interval_sec" = "3600"
)
```
- catalog2
```text
CREATE EXTERNAL CATALOG `hive_catalog_hms_test03`
PROPERTIES (
  "hive.metastore.type"  =  "hive",
  "hive.metastore.uris"  =  "thrift://xxxxxxxxxxx:xxxx",
  "type"  =  "hive",
  "metastore_cache_ttl_sec" = "60",
  "metastore_cache_refresh_interval_sec" = "1"
)
```
- catalog3
```text
CREATE EXTERNAL CATALOG `hive_catalog_hms_test04`
PROPERTIES (
  "hive.metastore.type"  =  "hive",
  "hive.metastore.uris"  =  "thrift://xxxxxxxx:xxxx",
  "type"  =  "hive",
  "metastore_cache_ttl_sec" = "3600",
  "metastore_cache_refresh_interval_sec" = "1"
)
```
# 步骤3 执行手动刷新，使partitionKeysCache缓存所有分区
- REFRESH EXTERNAL TABLE hive_catalog_hms_test04.sr_for_woater.jjg_336_orc_test_10 
![img_6.png](img_6.png)

# 步骤4 SQL查询
![img_7.png](img_7.png)
![img_8.png](img_8.png)

# 步骤5 Hive新增分区
# 步骤6 再次查询SQL
- SQL1 第一次查询没有数据，第二次查询有数据
- SQL2 查询始终没有数据
- SQL3 第一次查询就有数据
