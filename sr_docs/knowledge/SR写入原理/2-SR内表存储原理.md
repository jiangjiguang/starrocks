# 基本概念
## Partition
- 最小的逻辑管理单元

## Bucket(tablet)
- 各个tablet之间是没有数据交集的
- 最小的物理管理单元

## Rowset
- 一个tablet可能存在多个版本的增量数据，每个版本是一个rowset
- tablet是不不感知磁盘的，真正感知存储路路径的是rowset，每个rowset都应该有一个单独的磁盘⽬目录，比如我们在做磁盘迁移的时候，一个tablet的数据可能跨越了多个磁盘，这样实际上就要求每个rowset有⾃己的存储⽬目录
- rowset的设计要满⾜我们磁盘拷⻉的需求，⽐如我们把⼀个磁盘的数据和元数据都拷⻉一下到另外⼀个磁盘上或者把磁盘目录变更一下，系统应该是能够加载的。所以不能直接在rowset meta中存储data dir

## Segment
- 每个rowset可以根据文件大小，切分成多个文件

# 数据模型
- 列式存储，key-value列，key列全局有序，查询快速定位
- 全key唯一
- 每次导入是一个delta，听过Compaction合并

# 存储目录结构
- 通过storage_root_path 配置
- 按照大小进行分割，默认为256MB
- shard 是自动生成的，是随机的
- schema_hash  table的schema是会变的，针对每次schema change的版本生成一个 schema_hash
![img.png](img.png)

# Segment文件结构
- page：编码和压缩的基本单位
- 数据区和索引区都是以page为单位存储的
- 分为数据区、索引区、元数据区
![img_1.png](img_1.png)

## 数据区
- 按列存储，每列多个page，  page采用不同的压缩算法
- 根据数据类型的不同，进行不同的编码
![img_2.png](img_2.png)

## Page的格式
- Data存放了当前page的列数据，不同的类型不同的编码
- Null BitMap  当列可以为null的时候，对null值 做一个bitmap，使用RLE编码，用bool类型记录null值的行号
- FirstOrdinal 第一行的rowId 
![img_3.png](img_3.png)

## 类型不同编码不同
![img_4.png](img_4.png)

## 索引区
- 列粒度进行加载
- 通过多种索引获取行号
- 通过Ordinal Index获取page
- 读取page信息
![img_5.png](img_5.png)
### Ordinal Index
- 通过行号查询 列page 物理地址的方式
- Ordinal Index能够进行把列存储的数据 按照行 对齐，是一级索引
- 其它索引先获取行号 再通过Ordinal Index 查询page的具体位置
- 在一个segment里面始终按照 key（short key的索引）进行排序 存储的
- segment的 列page 是由 Ordinal Index 来管理的，Ordinal Index记录了page的具体位置 offset 大小 第一个数据项的行号等
- Ordinal Index是个稀疏索引
![img_6.png](img_6.png)

### ShortKeyIndex（前缀索引）
- 根据指定的前缀快速查询数据的方式
- ShortKeyIndex也是稀疏索引，每个1k生成一个索引项
- KeyBytes中存放了数据的索引项
- OffsetBytes中存放了索引项在OffsetBytes的偏移
![img_7.png](img_7.png)
### ZoneMap索引
- 分为SegmentZoneMap 和 PageZoneMaps的索引
![img_8.png](img_8.png)

### 索引的查询流程
- 首先根据segment行数 构建一个 row_bitmap 表示记录哪些数据需要读取，哪些数据不需要读取
- 当命中bitmap索引，因为其是精确索引，就不会再走下面的索引
- 生成好row_bitmap之后，会通过OrdinalIndex 找到索引的page，读取列数据
![img_9.png](img_9.png)

## 元数据区
### Footer
![img_10.png](img_10.png)


# 参考文档
- https://wingsgo.github.io/2020/02/24/doris-03-be_refactor_2019.html




