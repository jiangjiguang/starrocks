# 需求描述
- 本次需求中需要总结SR明细表（Duplicate Key）的内容，其它向主键表和聚合表会有专门的文档提供
- SR明细表的存储结构
  - 需要画出明细表存储的draw.io图
- SR明细表的写入详细流程
  - 需要画出关键节点的draw.io图
- SR明细表的写入的执行计划
  - 需要给出执行计划的具体内容，profile 和 下发过程都需要
- SR明细表的写入相关的资源限制
  - 不光写入侧的 workgroup 限制，还是要连带讲 mem_limit/memtable 配额/compaction 的影响
- SR明细表的写入相关的索引
  - 讲明细表可建哪些索引 + 写入时谁生成；
  - 再加 bitmap index / bloom filter / inverted index 对写入放大和 compaction 的影响（和你的“资源限制”章正好呼应，我推荐这个）；
  - 连查询时怎么用也讲（会跑出“写入”主题）。
- 只需要总结 stream_load 的过程就可以，其它先不考虑
- draw.io 需要你帮我画出来
# 约束
- 该需要的所有文档必须记录在该目录下面：sr_docs/specs/active/1-SR明细表写入原理与详细流程

# 目的
- 梳理总结SR明细表的需求，最终目的是面试

# 提料提供
- 我自己会使用stream_load接口写入明细表数据，给出FE和BE的日志
- 再结果SR源码，完成该需求