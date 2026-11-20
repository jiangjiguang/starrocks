# 问题复现
```sql
CREATE TABLE t1 (
    k1 bigint NULL,
    c1 bigint NULL
) ENGINE=OLAP
DUPLICATE KEY(`k1`)
DISTRIBUTED BY HASH(`k1`) BUCKETS 3
PROPERTIES (
    "replication_num" = "3",
    "in_memory" = "false",
    "storage_format" = "DEFAULT",
    "enable_persistent_index" = "false",
    "compression" = "LZ4"
);

CREATE TABLE t2 (
    k1 bigint NULL,
    c1 bigint NULL
) ENGINE=OLAP
DUPLICATE KEY(`k1`)
DISTRIBUTED BY HASH(`k1`) BUCKETS 3
PROPERTIES (
    "replication_num" = "3",
    "in_memory" = "false",
    "storage_format" = "DEFAULT",
    "enable_persistent_index" = "false",
    "compression" = "LZ4"
);

```

```sql
INSERT INTO t1
VALUES (0, 0),(1, 1),(2, 2),(3, 3),(4, 4),(5, 5),(6, 6),(7, 7),(8, 8),(9, 9),(10, 10),
       (11, 11),(12, 12),(13, 13),(14, 14),(15, 15),(16, 16),(17, 17),(18, 18),(19, 19),(20, 20),
       (21, 21),(22, 22),(23, 23),(24, 24),(25, 25),(26, 26),(27, 27),(28, 28),(29, 29),(30, 30),
       (31, 31),(32, 32),(33, 33),(34, 34),(35, 35),(36, 36),(37, 37),(38, 38),(39, 39),(40, 40),
       (41, 41),(42, 42),(43, 43),(44, 44),(45, 45),(46, 46),(47, 47),(48, 48),(49, 49),(50, 50),
       (51, 51),(52, 52),(53, 53),(54, 54),(55, 55),(56, 56),(57, 57),(58, 58),(59, 59),(60, 60),
       (61, 61),(62, 62),(63, 63),(64, 64),(65, 65),(66, 66),(67, 67),(68, 68),(69, 69),(70, 70),
       (71, 71),(72, 72),(73, 73),(74, 74),(75, 75),(76, 76),(77, 77),(78, 78),(79, 79),(80, 80),
       (81, 81),(82, 82),(83, 83),(84, 84),(85, 85),(86, 86),(87, 87),(88, 88),(89, 89),(90, 90),
       (91, 91),(92, 92),(93, 93),(94, 94),(95, 95),(96, 96),(97, 97),(98, 98),(99, 99);

insert into t2 select * from t1;

```
# SQL1-问题复现
## SQL
```sql
with w1 as (
  select vt1.k1, vt1.c1
  from t1 vt1 join [bucket] t1 vt2
  on vt1.k1 = vt2.k1
),
w2 as (
  select vt1.k1
  from w1 vt1 join [broadcast] t2 vt2
  on vt1.k1 = vt2.k1
),
w3_right as (
  select *
  from t1
  where c1 in (1, 4, 10, 20)
),
w3 as (
  select vt1.k1
  from w2 vt1 join [colocate] w3_right vt2
  on vt1.k1 = vt2.k1
)
select * from w3 order by k1;

```
## SQL1-问题复现 Profile
- 查询结果错误，且变少
![img_6.png](img_6.png)
## Profile分析
- 一共产生了4个Fragment：
- Fragment 0  33 ~ 114
- Fragment 1  115 ~ 2312
  - w3-p， w3-b，
  - w2-p，w2-b，
  - w1-p，w1-b，
  - 32（RF2）
  - 22（RF1 RF2）
  - 11（RF0 RF1 RF2）
- Fragment 2  2313 ~ 2675
  - 21（RF1 RF2）
- Fragment 3  2676 ~ 3096
  - 31（RF2）

## 生成的RF
- RF2：
  - 是local RF
  - 因为w3是COLOCATE JOIN，右侧是部分数据，所以产生的是local RF
- RF1：
  - 是global RF
  - 因为w2是BROADCAST JOIN，右侧是全量数据，所以产生的是global RF
- RF0
  - 是local RF
  - 因为w1是BUCKET JOIN，所有右侧的是部分数据，产生的local RF
## FAQ
- 为什么会产生查询数据变少？
  - 因为RF2是 local的，而w2是BROADCAST JOIN，需要右表是全量数据，生成glocal RF，32 算子应该得到全量数据，不应该把local RF下推到32
  - 那为什么RF2 可以下推到22算子？
- 因为w1是BUCKET JOIN，需要的右表是部分数据
  - 21和31算子 与 RF2在不同的Fragment，那为什么RF2 可以下推到它们？
# SQL1-问题修复
## Profile
![img_7.png](img_7.png)

# SQL2-broadcast改成bucket
```sql
explain verbose
with w1 as (
  select vt1.k1, vt1.c1
  from t1 vt1 join [bucket] t1 vt2
  on vt1.k1 = vt2.k1
),
w2 as (
  select vt1.k1
  from w1 vt1 join [bucket] t2 vt2
  on vt1.k1 = vt2.k1
),
w3_right as (
  select *
  from t1
  where c1 in (1, 4, 10, 20)
),
w3 as (
  select vt1.k1
  from w2 vt1 join [colocate] w3_right vt2
  on vt1.k1 = vt2.k1
)
select * from w3 order by k1;

```
## profile
- 查询结果正确
- 为什么也下推了RF2到32算子，而没有发生查询错误呢？
![img_8.png](img_8.png)

# SQL3-把SQL1的bucket去掉
```sql
explain verbose
with w2 as (
  select vt1.k1
  from t1 vt1 join [broadcast] t2 vt2
  on vt1.k1 = vt2.k1
),
w3_right as (
  select *
  from t1
  where c1 in (1, 4, 10, 20)
),
w3 as (
  select vt1.k1
  from w2 vt1 join [colocate] w3_right vt2
  on vt1.k1 = vt2.k1
)
select * from w3 order by k1;

```
## profile
- 查询结果正确
- 既然RF1 不准确了，那么为啥该结果是正确的呢？
![img_9.png](img_9.png)

# SQL4-把SQL1的bucket改成shuffle
```sql
explain verbose
with w1 as (
    select vt1.k1, vt1.c1
    from t1 vt1 join [shuffle] t1 vt2
    on vt1.k1 = vt2.k1
),
w2 as (
    select vt1.k1
    from w1 vt1 join [broadcast] t2 vt2
    on vt1.k1 = vt2.k1
),
w3_right as (
    select *
    from t1
    where c1 in (1, 4, 10, 20)
),
w3 as (
    select vt1.k1
    from w2 vt1 join [colocate] w3_right vt2
    on vt1.k1 = vt2.k1
)
select * from w3 order by k1;

```
## profile
- 查询结果正确
- 为什么21算子下推了 RF2，而22算子没有下推RF2呢？
![img_10.png](img_10.png)
# SQL5-把SQL1的colocate改成broadcast
## SQL
```sql
with w1 as (
    select vt1.k1,vt1.c1
    from t1 vt1 join [bucket] t1 vt2
on vt1.k1 = vt2.k1
),
w2 as (
select vt1.k1
from w1 vt1 join [broadcast] t2 vt2
on vt1.k1 = vt2.k1
),
w3_right as (
select *
from t1
where c1 in (1, 4, 10, 20)
),
w3 as (
select vt1.k1
from w2 vt1 join [broadcast] w3_right vt2
on vt1.k1 = vt2.k1
)
select * from w3 order by k1;

```
## profile
- 查询结果正确
![img_11.png](img_11.png)
## Profile分析
- 一共产生了5个Fragment：
- Fragment 0  33 ~ 114
- Fragment 1   115 ~ 2011
  - 42 w3  w2  w1
  - 11（RF0 RF1 RF2）
  - 22（RF1 RF2）
  - 32（RF2）
- Fragment 2   2012 ~ 2440
  - 21（RF1 RF2）
- Fragment 3   2441 ~ 2862
  - 31（RF2）
- Fragment 4   2863 ~ 3315
  - 41 

## 产生的RF
- RF2：
  - 是global RF
  - 因为w3是BROADCAST JOIN，所有右侧是全量数据，所以产生的是global RF
  - 可以下推到了不同的Fragment
- RF1：
  - 是global RF
  - 因为w3是BROADCAST JOIN，所有右侧是全量数据，所以产生的是global RF
  - 可以下推到了不同的Fragment
- RF0
  - 是local RF
  - 因为w1是BUCKET JOIN，所有右侧的是部分数据，产生的local RF
  - 只下推到了相同的 Fragment

## FAQ
- 该SQL的 RF下推和 SQL1-问题复现 Profile的RF 下推 完全一模一样，为啥本SQL就是正确的？
- 因为COLOCATE JOIN 改成了 BROADCAST JOIN，从而使RF2 从local RF变成了global RF，所以可以下推到了32 EXCHANGE算子

# 产生的RF
- 一共产生了3个RF，且都是
## RF0
- RF0 是21 OLAP_SCAN算子，经过22 EXCHANGE算子后，在构建build table 哈希表的时候，根据哈希表的数据生成的过滤条件
- 因为 w1是BUCKET JOIN，所以22 EXCHANGE算子的作用就是把右表的数据按照左边的分桶键重分布，这样就能做BUCKET JOIN
- RF0不是只有一份，而是每个BUCKET一份，而且互不相同
- 因为现在数据已经在每台机器上分布一致，所以RF可以下推到11 OLAP_SCAN算子

## RF1
- RF1 是31 OLAP_SCAN算子，经过32 EXCHANGE算子后，在构建build table 哈希表的时候，根据哈希表的数据生成的过滤条件
- w2 是BROADCAST JOIN，所以需要对右表进行广播，32 EXCHANGE算子就是合并数据，为广播全量数据做准备
- 如果 32 EXCHANGE没有经过 RF2的过滤，那么生成的RF1 就是根据全量数据生成的过滤条件，自然可以下推到 11 21 22 三个算子
- 但是 32 EXCHANGE 已经经过 RF2的过滤，所以这时生成的RF1 在每个机器上是不同的，有因为 左表的数据没有发生重分布，所以RF1 只能下推到11 和22，不能下推到21算子

## RF2
- RF2 是41 OLAP_SCAN算子，经过42 EXCHANGE算子后，在构建build table 哈希表的时候，根据哈希表的数据生成的过滤条件
- 在经过 w1 BUCKET JOIN 和 w2 BROADCAST JOIN后，左表的数据没有发生重分布，所以w3 右表的数据 和 左表 满足 COLOCATE JOIN 的条件，故而w3的右表只需要进行本地的 LOCAL_EXCHANGE 即可 与w3的左表进行 COLOCATE JOIN 操作
- 所以RF2在每台机器上的 过滤条件并不相同
- 那么为什么 RF2能 下推到22 EXCHANGE 和 32 EXCHANGE，而不能下推到 21 OLAP_SCAN 和 31 OLAP_SCAN呢？
  - 能下推到 22 和 32 的原因是，经过了 EXCHANGE_SOURCE之后，数据已经进行了重分布，变得和左表一致，所以可以下推
  - 不能下推到21 OLAP_SCAN 和 31 OLAP_SCAN算子的原因是，21 和 31 算子还没有进行数据重分布，而每个机器上的 RF2又是不同的，所以21 和 31的 OLAP_SCAN 算子 经过了RF2的过滤之后，就会出现错误

# 默认配置
```sql
set global enable_global_runtime_filter = true;
set global global_runtime_filter_probe_min_size = 102400;

```

# 复现问题配置
```sql
set enable_global_runtime_filter = true
set global_runtime_filter_probe_min_size = 0;

```

# 复现流程
- 设置以下session， 问题必现
```sql
set enable_global_runtime_filter = true;
set global_runtime_filter_probe_min_size = 0;

```
- 关闭GRF，查询结果正确
```sql
set enable_global_runtime_filter = false
```
- 升级后，设置以下session，问题修复
```sql
set enable_global_runtime_filter = true;
set global_runtime_filter_probe_min_size = 0;

```