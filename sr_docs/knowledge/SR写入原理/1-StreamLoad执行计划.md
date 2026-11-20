# 基本知识
- 在BE中所有的执行计划由FragmentMgr管理
  - BE获取到导入的执行计划后，提交到FragmentMgr的线程池执行
- 每个导入执行计划由PlanFragmentExecutor负责
- Stream Load的导入执行计划只有一个Fragment
  - BrokerScanNode负责实时读取流式数据，并将CSV格式或JSON格式的数据行转为Doris的Tuple格式
  - OlapTableSink负责将数据按照分区和分桶规则，发送到对应的Executor BE节点
- 每个数据行对应哪个Executor BE节点是由数据行所在的Tablet存储在哪些BE上决定的
- 可以根据数据行的PartitionKey和DistributionKey确定该行数据所在的Partition和Tablet
- 每个Tablet及其副本存储在哪台BE节点上是在Table或Partition创建时就已经确定的

# 执行计划的组成
- StreamLoad的执行计划由两部分组成：
  - OlapTableSink
  - FILE_SCAN_NODE
```text
I20251210 01:09:34.998197 139795078076160 plan_fragment_executor.cpp:498] Fragment 624107b4-dd14-e80c-8c2e-1808697f1fbc:(Active: 247.143ms, non-child: 0.00%)
   - InstanceAllocatedMemoryUsage: 8.02 MB
   - InstanceDeallocatedMemoryUsage: 8.01 MB
   - InstancePeakMemoryUsage: 8.02 MB
   - MemoryLimit: -1.00 B
   - RowsProduced: 1
  OlapTableSink:(Active: 8.672ms, non-child: 3.51%)
     - TxnID: 116405
     - IndexNum: 1
     - ReplicatedStorage: true
     - AutomaticPartition: false
     - AutomaticBucketSize: 0
     - AllocAutoIncrementTime: 134.000ns
     - CloseWaitTime: 5.272ms
     - OpenTime: 2.896ms
     - PrepareDataTime: 83.538us
       - ConvertChunkTime: 11.312us
       - ValidateDataTime: 34.215us
     - RowsFiltered: 0
     - RowsRead: 1
     - RowsReturned: 1
     - RpcClientSideTime: 4.734ms
     - RpcServerSideTime: 3.109ms
     - RpcServerWaitFlushTime: 0.000ns
     - SendDataTime: 97.130us
       - PackChunkTime: 15.067us
       - SendRpcTime: 106.249us
         - CompressTime: 0.000ns
         - SerializeChunkTime: 36.745us
       - WaitResponseTime: 0.000ns
  FILE_SCAN_NODE (id=0):(Active: 241.625ms, non-child: 97.77%)
     - BytesRead: 0
     - IOTaskExecTime: 0.000ns
     - IOTaskWaitTime: 0.000ns
     - NumDiskAccess: 0
     - PeakMemoryUsage: 0
     - RowsRead: 0
     - RowsReturned: 1
     - RowsReturnedRate: 4.00 /sec
     - ScanTime: 241.492ms
     - ScannerQueueCounter: 1
     - ScannerQueueTime: 16.626us
     - ScannerThreadsInvoluntaryContextSwitches: 0
     - ScannerThreadsTotalWallClockTime: 0.000ns
       - MaterializeTupleTime(*): 0.000ns
       - ScannerThreadsSysTime: 0.000ns
       - ScannerThreadsUserTime: 0.000ns
     - ScannerThreadsVoluntaryContextSwitches: 0
     - TotalRawReadTime(*): 0.000ns
     - TotalReadThroughput: 0.00 /sec
    DataSource:
       - DataSourceType: FileDataSource
       - FileScanner: 0
         - CastChunkTime: 0.000ns
         - CreateChunkTime: 155.264us
         - FileReadCount: 3
         - FileReadTime: 392.928us
         - FillTime: 36.555us
         - MaterializeTime: 103.380us
         - ReadTime: 0.000ns
       - ScannerTotalTime: 241.322ms
```

# 执行计划的执行
- PlanFragmentExecutor执行一个具体的导入计划由Prepare、Open和Close三个阶段组成
## Prepare
- 在Prepare阶段，主要对来自FE的导入执行计划进行解析
## Open
- 会打开ConnectorScanNode和OlapTableSink
- ConnectorScanNode负责每次读取一个Batch的实时数据
- OlapTableSink负责调用BRPC将每一个Batch的数据发送到其他Executor BE节点
## Close