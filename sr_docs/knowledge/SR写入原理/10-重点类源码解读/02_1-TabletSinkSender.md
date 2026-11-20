# 关键属性
- _index_id_to_tablet_be_map
  - index_id -> (tablet_id -> bes) map
- _vectorized_partition
- _channels
- _node_channels
- _output_expr_ctxs
- _enable_replicated_storage
- _write_quorum_type
- _num_repicas
# TabletSinkSender::_send_chunk_by_node
- 主要逻辑如下
- 对 channel->_node_channels 进行遍历处理
  - 目的就是 把每行数据 分发到不同的 NodeChannel
  - _node_select_idx  存储的是 这一批写入数据的 行号
![img_10.png](img_10.png)
- 接下来就是调用 node->add_chunk(chunk, _tablet_ids, _node_select_idx, 0, _node_select_idx.size()) 进行具体的发送环节

# send_chunk
- _tablet_ids
- 关键代码如下
![img_11.png](img_11.png)