# 基本知识
- Doris中的Table可能会有Rollup或物化视图，每一个Table及其Rollup、物化视图都称为一个Index
- 数据分发过程中，IndexChannel会维护一个Index的数据分发通道，Index下的Tablet可能会有多个副本（Replica），并分布在不同的BE节点上，
- NodeChannel会在IndexChannel下维护一个Executor BE节点的数据分发通道，
- 因此，OlapTableSink下包含多个IndexChannel，每一个IndexChannel下包含多个NodeChannel
- SR自3.X版本开始 支持自增列 AUTO_INCREMENT

# 主要属性
- OlapTableSchemaParam
![img.png](img.png)
- OlapTableIndexSchema
![img_1.png](img_1.png)
- OlapTablePartitionParam
![img_2.png](img_2.png)
- TOlapTableIndexTablets
![img_3.png](img_3.png)
- OlapTableLocationParam
![img_4.png](img_4.png)
- StarRocksNodesInfo
![img_5.png](img_5.png)
- TOlapTableIndexTablets
![img_6.png](img_6.png)

# 主要逻辑
- When OlapTableSink::open() called, there will be a consumer thread running in the background.
- When you call OlapTableSink::send(), you will be the productor who products pending batches.
- 主要有4个方法：preparing, opening, adding chunks, closing
- try_open
  - Tries to open the AsyncDataSink asynchronously.
  - call order: try_open() -> [is_open_done()] -> open_wait()
- try_close
  - Tries to close the AsyncDataSink asynchronously.
  - call order: try_close() -> [is_close_done()] -> close_wait()

## Status OlapTableSink::init(const TDataSink& t_sink, RuntimeState* state)
- _schema 信息
```text
tuple_desc=Tuple(id=0 size=-1 
slots=[
Slot(id=0 type=DATETIME name=__time col_unique_id=0 col_physical_name= null=(offset=-1 mask=0)), 
Slot(id=1 type=VARCHAR(65533) name=app_version col_unique_id=1 col_physical_name= null=(offset=-1 mask=40)), 
Slot(id=2 type=VARCHAR(65533) name=channel col_unique_id=2 col_physical_name= null=(offset=-1 mask=40)), 
Slot(id=3 type=VARCHAR(65533) name=f_strive_time col_unique_id=3 col_physical_name= null=(offset=-1 mask=40)), 
Slot(id=4 type=DOUBLE name=total_price col_unique_id=4 col_physical_name= null=(offset=-1 mask=0)), 
Slot(id=5 type=BIGINT name=count col_unique_id=5 col_physical_name= null=(offset=-1 mask=0)), 
Slot(id=6 type=FLOAT name=status col_unique_id=6 col_physical_name= null=(offset=-1 mask=0))])
```
- _schema->init
- _vectorized_partition->init(state))
  - 把_schema中所有的slot生成一个map
  - 分别找到分区列 和 分桶列的 map
- _create_partition_keys(t_part.end_keys, &part->end_key
  - OlapTablePartitionParam::_create_partition_keys(const std::vector<TExprNode>& t_exprs, ChunkRow* part_key)
  - 该方法的功能就是通过 t_exprs  生成 part_key
  - part_key其就是包含具体的分区键的列信息
## OlapTableSink::prepare(RuntimeState* state)

## _init_node_channels
- 该方法是在prepare阶段执行
- 该方法的目的就是生成：
1. std::vector<PTabletWithPartition> tablets;
   tablet_id
   partition_id
   tablet的replica
2. std::unordered_map<int64_t, std::vector<int64_t>> tablet_to_be;
   tablet_to_be.emplace(tablet, location->node_ids);
3. 根据 tablets 生成 IndexChannel
   IndexChannel 的init 就是生成tablets中的NodeChannel
- 主要代码逻辑如下：
```text
循环遍历_schema->indexes()
循环处理 partitions
拿到 当前第i个index的tablets
生成 PTabletWithPartition 对象
_location 在拿到tablet对应的BE
```
![img_7.png](img_7.png)

## _automatic_create_partition
- 什么情况，才会调用该方法？
- 其实也是通过调用FE Leader节点创建的
## _update_immutable_partition
- 什么情况，才会调用该方法？
- 更新不可变分区

# _send_chunk
- nonblocking  0  就是阻塞的  具体的行为是什么 ？
- state->desc_tbl().debug_string() 信息如下
```text
Tuple(id=1 size=-1 slots=[
Slot(id=7 type=DATETIME name=__time col_unique_id=-1 col_physical_name= null=(offset=-1 mask=40)), 
Slot(id=8 type=VARCHAR(65533) name=app_version col_unique_id=-1 col_physical_name= null=(offset=-1 mask=40)), 
Slot(id=9 type=VARCHAR(65533) name=channel col_unique_id=-1 col_physical_name= null=(offset=-1 mask=40)), 
Slot(id=10 type=VARCHAR(65533) name=f_strive_time col_unique_id=-1 col_physical_name= null=(offset=-1 mask=40)), 
Slot(id=11 type=DOUBLE name=total_price col_unique_id=-1 col_physical_name= null=(offset=-1 mask=40)), 
Slot(id=12 type=FLOAT name=status col_unique_id=-1 col_physical_name= null=(offset=-1 mask=40)), 
Slot(id=13 type=BIGINT name=count col_unique_id=-1 col_physical_name= null=(offset=-1 mask=40))])

Tuple(id=0 size=-1 slots=[
Slot(id=0 type=DATETIME name=__time col_unique_id=0 col_physical_name= null=(offset=-1 mask=0)), 
Slot(id=1 type=VARCHAR(65533) name=app_version col_unique_id=1 col_physical_name= null=(offset=-1 mask=40)), 
Slot(id=2 type=VARCHAR(65533) name=channel col_unique_id=2 col_physical_name= null=(offset=-1 mask=40)), 
Slot(id=3 type=VARCHAR(65533) name=f_strive_time col_unique_id=3 col_physical_name= null=(offset=-1 mask=40)), 
Slot(id=4 type=DOUBLE name=total_price col_unique_id=4 col_physical_name= null=(offset=-1 mask=0)), 
Slot(id=5 type=BIGINT name=count col_unique_id=5 col_physical_name= null=(offset=-1 mask=0)), 
Slot(id=6 type=FLOAT name=status col_unique_id=6 col_physical_name= null=(offset=-1 mask=0))])
```
- chunk->debug_columns()  得出的是 可为null 和常量信息
  - nullable[1, 1, 1, 1, 1, 1, 1] const[0, 0, 0, 0, 0, 0, 0]  
- 关键方法：_tablet_sink_sender->send_chunk(_schema.get(), _partitions, _tablet_indexes, _validate_select_idx, _index_id_partition_ids, chunk)
  - _partitions  存储的是 每行数据 属于哪个分区
  - _tablet_indexes 存储的是 每行数据 属于哪个分桶
  - _validate_select_idx  就是 真正验证通过的行号
  - _index_id_partition_ids  需要在sender中进行赋值，表示一个index 要写哪些分区
![img_8.png](img_8.png)
## _validate_data
- 结果会输出 _validate_selection  的vector 其大小 = 行数，1 代码改行数据合法 0 代表不合法 已经被过滤
- 对 _output_tuple_desc->slots() 进行循环
- 针对 每列 每行 进行验证
- VALID_SEL_OK_AND_NULL
  - 代表是一个验证通过 并且 合法的可写入的值
  - 但是它又是null值，后续不需要验证
- 注意看这行代码   _validate_selection[j] &= 0x1;
  - 如果一行 数据 已经不合法 则_validate_selection[j] 就是 0 则 进行& 操作 还是0，则该行数据就不需要再 校验
- 字符串校验
  - 只校验了字符串的长度
- DECIMALV2
  - 如果 大于 _max_decimalv2_val  或 小于 _min_decimalv2_val，则就是报错
- DECIMAL32
  - datum > max_decimal || datum < min_decimal)  就会报错
- DECIMAL64
  - DECIMAL128
- MAP
  - remove_duplicated_keys

## AddBatchCounter
## NodeChannel
## IndexChannel
## TabletSinkSender
- 首先看一下其是如何生成的
![img_9.png](img_9.png)