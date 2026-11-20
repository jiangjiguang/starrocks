# 类图
![img_11.png](img_11.png)

# 数据分发的分区分桶规则
## DeltaWriter
- NodeChinnel 会先缓存一批，拼成rowbatch，最后发送到DeltaWriter
![img_12.png](img_12.png)

# 写入流程
- 每次导入会生成一个LoadChannel，其会维护导入的通道，通过多次调用其AddBatch接口，批量写，知道写入的数据操作完成 
- LoadChannel会创建一个TabletsChannel 去执行具体的导入操作
- 一个TabletsChannel 可以对应多个tabletId，一次数据可以写到多个tablet中
- 每条数据都由DeltaWriter写入，先写到Memtable中，当写满了之后 会异步的flush生成segment，进行持久化
- 整个这一次导入会生成一个rowset，数据导入之后，DeltaWriter再提交一个事务，FE会调用publish ,让事务生效
![img_13.png](img_13.png)

# DeltaWriter
## init方法
- 开启事务
  - 这里的事物是BE的事务
  - FE的事物管理的是各导入过程中所有BE的数据同时生效或者rowback
  - BE的事务只是管理本次导入的tablet的事务
- 创建RowsetWriterContext
- 创建flush hander
  - 控制了memtable 数据落盘的过程
![img_24.png](img_24.png)
## write方法
- 从流过来的数据，写入memtable
![img_23.png](img_23.png)
## segment文件写入流程
- 当memtable满了之后，会将数据flush磁盘中，并且生成segment
![img_22.png](img_22.png)
## memtable
- memtable使用跳表对数据进行排序的数据结构
![img_20.png](img_20.png)
- flush
![img_21.png](img_21.png)
## BetaRowsetWriter
- 其主要工作保持写入的事物性
![img_18.png](img_18.png)
- 向FE提交publish请求
![img_19.png](img_19.png)
## SegmentWriter
![img_17.png](img_17.png)
## ColumnWriter
![img_16.png](img_16.png)
## PageIO
- 实际写入到磁盘
![img_15.png](img_15.png)
## OrfinalIndexWriter
- 64K生成一个page
![img_14.png](img_14.png)