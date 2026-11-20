# be.out 日志
```text
tracker:jemalloc_metadata consumption: 16565350320
tracker:jemalloc_fragmentation consumption: 3588097735
tracker:query_pool consumption: 74895768
tracker:query_pool/connector_scan consumption: 144650524
tracker:load consumption: 0
tracker:metadata consumption: 49935317
tracker:tablet_metadata consumption: 1170488
tracker:rowset_metadata consumption: 2880493
tracker:segment_metadata consumption: 5114012
tracker:column_metadata consumption: 40770324
tracker:tablet_schema consumption: 11520
tracker:segment_zonemap consumption: 3967038
tracker:short_key_index consumption: 398
tracker:column_zonemap_index consumption: 7658308
tracker:ordinal_index consumption: 14860816
tracker:bitmap_index consumption: 0
tracker:bloom_filter_index consumption: 0
tracker:compaction consumption: 0
tracker:schema_change consumption: 0
tracker:column_pool consumption: 0
tracker:page_cache consumption: 3667756144
tracker:jit_cache consumption: 6076456
tracker:update consumption: 53384
tracker:chunk_allocator consumption: 0
tracker:passthrough consumption: 0
tracker:clone consumption: 0
tracker:consistency consumption: 0
tracker:datacache consumption: 221371468792
tracker:replication consumption: 0
*** Aborted at 1765949408 (unix time) try "date -d @1765949408" if you are using GNU date ***
PC: @          0x400e56b starrocks::pipeline::FragmentExecutor::execute(starrocks::ExecEnv*)
*** SIGSEGV (@0x58) received by PID 21 (TID 0x7f8bde911700) from PID 88; stack trace: ***
    @     0x7f8d22c2320b __pthread_once_slow
    @          0x7667740 google::(anonymous namespace)::FailureSignalHandler(int, siginfo_t*, void*)
    @     0x7f8d23a9c54f os::Linux::chained_handler(int, siginfo_t*, void*)
    @     0x7f8d23aa23b8 JVM_handle_linux_signal
terminate called after throwing an instance of 'std::system_error'
  what():  Resource temporarily unavailable
    @     0x7f8d23a93db8 signalHandler(int, siginfo_t*, void*)
    @     0x7f8d22c2c630 (/usr/lib64/libpthread-2.17.so+0xf62f)
    @          0x400e56b starrocks::pipeline::FragmentExecutor::execute(starrocks::ExecEnv*)
    @          0x67f72d3 starrocks::PInternalServiceImplBase<starrocks::PInternalService>::_exec_plan_fragment_by_pipeline(starrocks::TExecPlanFragmentParams const&, starrocks::TExecPlanFragmentParams const&)
    @          0x67fe501 starrocks::PInternalServiceImplBase<starrocks::PInternalService>::_exec_plan_fragment(brpc::Controller*, starrocks::PExecPlanFragmentRequest const*)
    @          0x6808cda starrocks::PInternalServiceImplBase<starrocks::PInternalService>::_exec_plan_fragment(google::protobuf::RpcController*, starrocks::PExecPlanFragmentRequest const*, starrocks::PExecPlanFragmentResult*, google::protobuf::Closure*)
    @          0x33ff4bd starrocks::PriorityThreadPool::work_thread(int)
    @          0x7626c27 thread_proxy
    @     0x7f8d22c24ea5 start_thread
    @     0x7f8d22025b0d __clone
start time: Wed Dec 17 13:38:57 CST 2025, server uptime:  13:38:57 up 466 days, 22:50,  0 users,  load average: 244.79, 1750.30, 1189.70
<jemalloc>: Number of CPUs detected is not deterministic. Per-CPU arena disabled.
Ignored unknown config: default_rowset_type
Ignored unknown config: enable_starrocks_on_hive
Ignored unknown config: datacache_disk_path
Ignored unknown config: datacache_meta_path
3.3.6-116 RELEASE (build bbad57b)
```