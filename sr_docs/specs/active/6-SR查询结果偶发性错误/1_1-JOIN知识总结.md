# 常见Join类型
![img.png](img.png)

# 基本知识
- 两表Join时，会生成 Build Table（构建表） 和 Probe Table（探测表）
  - Build Table 使用join key 生成 hash table
  - 执行join时，会遍历一次Probe Table，根据join key去Build Table找相同key的数据
- 为什么 大表为 Probe Table，小表为 Build Table ？
  - Probe Table 是一条条执行的，可以部分放到磁盘
  - Probe Table 只遍历一遍，每次都需要去Build Table 查找数据
  - Build Table 需在在其中 根据join key查找，因此最好全部放到内存
# Shuffle Hash Join
## 原理
- 在hash join之前，先进行shuffle操作
- 按照join key 对两个表中的数据进行重分布，两张表中 join key相同的数据，被分配到相同的机器，因此数据所在的机器和真正执行的机器并不相同
- 在执行的机器上 构建 Build Table 和 Probe Table 进行join操作
![img_1.png](img_1.png)
## 执行过程
- 确定参与join的两张表，哪个是build table，哪个是probe table。
  - 在生成执行计划时，通过Join Reorder 优化规则进行优化
- 进行shuffle操作，根据join key把 两张表中相同key的数据分布到相同的机器
- 生成build table 和 probe table
  - 把join key取hash，整行数据作为value，构建Map，从而生成build table
  - probe table直接形成列表
- 遍历probe table生成的列表，根据join key生成hash，然后去build table 查找数据，找到数据行，合并在一起 生成更大的行

## 缺点
- 两张表都需要按照join key重分布数据到不同的机器，这就产生了一些问题：
  - 网络传输
  - 数据的序列化和反序列化。就是需要把Java或者C++对象转成二进制以进行网络传输，然后再把二进制反序列化为Java或C++对象
- 对大数据而言，主要的耗时瓶颈点有两个：
  - 压缩和解压缩
  - 序列化和反序列化
# Broadcast Hash Join
## 原理
- 在hash join之前，先进行broadcast操作
- 不会对两张表中的数据进行重分布，而是把其中的一张小表广播到大表所在的所有机器上
- 直接在大表所在的机器上进行hash join操作。把大表生成probe table，小表根据join key生成build table，然后与Shuffle Hash Join一样执行 hash join的操作

## 执行过程
- 确定参与join的两张表，哪个是build table，哪个是probe table
- 判断build table是否小到可以进行broadcast
- 把小表broadcast到大小所在的所有机器上
- 在大表所在的机器上，把大表生成probe table表，小表根据join key生成build table
- 遍历probe table生成的列表，根据join key生成hash，然后去build table 查找数据，找到数据行，合并在一起 生成更大的行

## 优缺点
- 与Shuffle Hash Join相比，仅仅只需要小表进行序列化、反序列化、网络传输等操作，大表不需要。但是当小表大到一定程度，内存放不下，broadcast join 就不再适用
- 只适用于大表join小表的情况，大表join大表依然需要Shuffle Hash Join

# Bucket Shuffle Join
## 原理
- Bucket Shuffle Join 是在 Broadcast的基础上进一步优化，将B表按照A表的数据分布，shuffle到A表所在上的机器
- 与Shuffle Hash Join相比，少了A表数据的shuffle，只shuffle B表数据
- 其思路就是：在FE之中保存了SR每个表的数据分布信息，如果join语句命中了表的数据分布列，应该使用数据分布信息来减少join语句的网络与内存开销
## 执行过程
- 根据join key和分桶键确认是否走Bucket Shuffle Join
- 根据probe table的数据分布，将build table按照join key 重分布到probe table所在的机器
- 把probe table构建成列表，重新分布过来的build table的部分数据 根据join key构建成Map
- 遍历probe table表，然后去build table 查找数据，找到数据行，合并在一起 生成更大的行
## 适用场景
- 只生效于Join条件为等值的场景，因为需要hash来确定数据分布
- join条件中必须包含两张表的分桶列，尤其是左表
- 不同数据类型的hash值的计算结果不同，所以左表的分桶列的类型与右表join列的类型需要保持一致
- 因为每个分区的数据分布可能不同，因此需要保证左表为单分区时生效，所以需要where条件使分区剪裁策略能够生效

# Colocate Join
## 原理
- 可以有效避免数据网络传输开销，提高查询性能
- Join的所有表需要在建表时为其指定一个 Colocation Group（CG），同一 CG 内的表需遵循相同的 Colocation Group Schema（CGS），即表对应的分桶副本具有一致的分桶键、副本数量和副本放置方式。如此可以保证同一 CG 内，所有表的数据分布在相同一组 BE 节点上。
- 当 Join 列为分桶键时，计算节点只需做本地 Join，从而减少数据在节点间的传输耗时，提高查询性能
- Colocate Join 支持等值 Join
- 支持跨库

## 如何使用
- 创建表时指定colocate_with属性
```text
CREATE TABLE tbl (k1 int, v1 int sum)
DISTRIBUTED BY HASH(k1)
PROPERTIES(
    "colocate_with" = "group1"
);
```
## CG 内的表的限制
- 同一 CG 内的表的分桶键的类型、数量和顺序完全一致，并且桶数一致
  - 分桶键，即在建表语句中 DISTRIBUTED BY HASH(col1, col2, ...) 中指定一组列
  - 分桶键决定了一张表的数据通过哪些列的值进行 Hash 划分到不同的 Bucket Seq 下
  - 同 CG 的表的分桶键的名字可以不相同
- 分桶列的定义在建表语句中的出现次序可以不一致，但是在 DISTRIBUTED BY HASH(col1, col2, ...) 的对应数据类型的顺序要完全一致
  - 同一个 CG 内所有表的所有分区的副本数必须一致
  - 同一个 CG 内所有表的分区键，分区数量可以不同
# Sort Merge Join
- SR不支持该Join方式，所以只做简单介绍
## 执行过程
- shuffle阶段：将两张表根据join key重分区到其它机器
- sort阶段：对单个分区的两张表分别进行排序
- merge阶段：对排序好的两张表执行join操作，也就是合并两个有序数据组

# 总结
- 假设HashJoinNode为3
- Join的优先级： Colocate Join -> Bucket Shuffle Join -> Broadcast Join -> Shuffle Join
![img_2.png](img_2.png)

# 参考命令
```text
-- 查看每个 Database 包含的 Colocation Group 信息
SHOW PROC '/colocation_group';

-- 查看特定 Group 的数据分布情况
SHOW PROC '/colocation_group/GroupId';

-- 修改表的CG
ALTER TABLE tbl SET ("colocate_with" = "group_name");

-- 删除表的CG
ALTER TABLE tbl SET ("colocate_with" = "");
```
