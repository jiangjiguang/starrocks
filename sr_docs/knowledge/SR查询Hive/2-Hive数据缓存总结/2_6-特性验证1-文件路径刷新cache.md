# 结果报告
- 默认情况下，该cache的参数
  - expireAfterWrite = 36小时
  - refreshAfterWrite = 60秒 也就是当达到60秒时，第一个线程会刷新拿到最新数据，其它现在在第一个线程刷新完成之前到达的话，会立即拿到旧数据返回
- 使用 insert overwrite 后
  - 原来的数据文件任然能够查到
  - 在remote_file_cache_refresh_interval_sec 时间内，任然查到的是旧数据
  - 超过remote_file_cache_refresh_interval_sec时间，查到的是新数据

# 步骤1 关闭周期刷新
- enable_background_refresh_connector_metadata 为false
- 重启fe

# 步骤2 创建catalog
- remote_file_cache_refresh_interval_sec 设置为3600 秒
```text
CREATE EXTERNAL CATALOG `hive_catalog_hms_test01`
PROPERTIES (
  "hive.metastore.type"  =  "hive",
  "hive.metastore.uris"  =  "thrift://xxxxxxxx:xxxx",
  "type"  =  "hive",
  "remote_file_cache_refresh_interval_sec" = "3600"
)
```

# 步骤3 SQL查询
- SQL1 使用默认的catalog
```text
select /*+ SET_VAR(enable_datacache_io_adaptor = false, enable_profile = true) */ 
  c1,count(1) as cc from hive_catalog_hms.sr_for_woater.jjg_336_orc_test_10 
where dt='2025-03-12' 
group by c1
order by cc desc
limit 10;
```
- SQL2 使用新建的catalog
```text
select /*+ SET_VAR(enable_datacache_io_adaptor = false, enable_profile = true) */ 
  c1,count(1) as cc from hive_catalog_hms_test01.sr_for_woater.jjg_336_orc_test_10 
where dt='2025-03-12' 
group by c1
order by cc desc
limit 10;
```
- 查询结果一样
# 步骤4 hive表分区 insert overwrite
# 步骤5 再次查询
- 约1分钟后 sql1的查询结果改变，sql2的查询结果不变
# 步骤6 查看源码
- SQL1 查到的新文件
![img_4.png](img_4.png)
- SQL2 查到的旧文件
![img_5.png](img_5.png)