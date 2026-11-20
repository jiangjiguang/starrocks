# 主要作用
# 主要属性
- _index_tablets_map  存储的是indexId  和 tablet信息
- _index_tablet_ids_map  存储的是indexId  和 tabletId
- _max_parallel_request_size  就是 load_dop
  - 每个写入并行度 新建一个 auto closure = new ReusableClosure<PTabletWriterAddBatchResult>();
- _next_packet_seq
- _request_queue
- _next_packet_seq
- _max_parallel_request_size
- _current_request_index
- _add_batch_closures
- _stub
  - owns_channel_

# NodeChannel::init(RuntimeState* state)
- 初始化
  - _write_quorum_type
  - _add_batch_closures
  - _max_parallel_request_size
  - _compress_type
  - _rpc_request
- _index_tablets_map
  - 有多少个表，就需要创建相应数量的request
- load_dop
  - 有多少load_dop，就需要新建相应数量的ReusableClosure
- _write_quorum_type
  - 执行写策略

# Status NodeChannel::_serialize_chunk(const Chunk* src, ChunkPB* dst)
# NodeChannel::add_chunk
- Chunk* input
- std::vector<int64_t>& tablet_ids
  - 存储的是本BE节点要发送的tablet
- std::vector<uint32_t>& indexes
  - indexes  存储的是 这一批写入数据的 行号
- uint32_t from
  - 从哪一行开始发送
- uint32_t size
  - 发送多少行
- 主要作用
  - _cur_chunk  就是 输入数据 Chunk* input 的空复制
![img_12.png](img_12.png)
  - is_full
![img_13.png](img_13.png)
- 开始进行写入流程
- append data
  - 把数据 写进 _cur_chunk
  - 添加tablet  req->add_tablet_ids(tablet_ids[indexes[from + i]]);
- chunk not full
- chunk full push back to queue
  - _request_queue.emplace_back(std::move(_cur_chunk), _rpc_request);
- check last request

# NodeChannel::_send_request(bool eos, bool finished)
- 从_request_queue弹出 需要发送的AddMultiChunkReq
  - 第一个是 chunk，第二个是rpc_request