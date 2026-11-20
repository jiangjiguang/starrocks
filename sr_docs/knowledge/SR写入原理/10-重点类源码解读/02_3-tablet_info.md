# OlapTableSchemaParam::init(const POlapTableSchemaParam& pschema)
- _db_id
- _table_id
- _version  此处 _version 表示什么意思？
- index->index_id = p_index.id();
- index->schema_hash = p_index.schema_hash();
  - schema_hash 是怎么生成的？
- p_index.has_column_param()
  - has_column_param 表示什么意思 ？
- p_index.has_schema_id() && p_index.schema_id() > 0
  - 代码中备注 Older version FE may incorrectly set the schema id to 0
  - schema_id 是什么意思
- p_index.column_to_expr_value()
  - column_to_expr_value 看一下？
# OlapTableSchemaParam::init(const TOlapTableSchemaParam& tschema, RuntimeState* state)
- t_index.__isset.column_param
- __isset  属性

# OlapTablePartitionParam::init(RuntimeState* state) 
- part->id 该id 就是实际的分区Id
- _partitions的存储 _partitions.emplace(part->id, part);
- _partition_columns 中会记录所有分区，如 [2025-11-24 00:00:00, 2025-11-25 00:00:00]
- _partitions_map[&part->end_key].push_back(part->id);

# OlapTablePartitionParam::_find_tablets_with_range_partition
- Chunk* chunk
- Columns partition_columns
  - 分区列
- std::vector<OlapTablePartition*>* partitions
  - 分区
  - index_id  和 table_id 没有 必然的联系，但是一般比 table_id大1
  - 详细细节请看 FE的 createTable 方法
- std::vector<uint32_t>* indexes
  - 每行分桶列的hash值
- std::vector<uint8_t>* selection
  - 被选择的行
- std::vector<int>* invalid_row_indexs
- std::vector<std::vectorstd::string>* partition_not_exist_row_values
- _partitions[it->second[(*indexes)[i] % it->second.size()]]
  - (*indexes)[i]  是第i行 分桶列的 hash只
  - it->second.size() 是指该分区的 partId的数量，一般是1
- _partitions[it->second[(*indexes)[i] % it->second.size()]]  就是该行数据写到哪个分区

# OlapTablePartitionParam::find_tablets
- 该方法是关键方法，作用就是计算每行数据，属于哪个分区、哪个分桶
- partitions  存储的是 每行数据属于哪个分区
- indexes     存储的是 每行数据属于哪个分桶