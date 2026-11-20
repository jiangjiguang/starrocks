# 步骤1 代码入口
- starrocks_be.cpp Status init_datacache 方法

# 步骤2 计算初始
- 初始化 mem_quota_bytes
- 计算磁盘配额
- 如果已经在BE中配置了磁盘配额，则datacache_auto_adjust_enable为false

# 步骤3 调整磁盘
- 代码位置 disk_space_monitor.cpp DiskSpaceMonitor::adjust_spaces
- _update_disk_stats
  - 得出 磁盘总容量 和 可用容量
- 检查磁盘调整是否开启
  - 如果没有开启，则不进行磁盘调整
- _init_spaces_by_cache_dir
  - 计算出来 _total_cache_quota
- _adjust_spaces_by_disk_usage
  - 立即进行磁盘调整

# 步骤4 StarCache对象初始化
- 代码位置 starcache_wrapper.cpp StarCacheWrapper::init

# 步骤5 刷新配额
- 代码位置 block_cache.cpp BlockCache::_refresh_quota()
- metrics.mem_quota_bytes
- metrics.disk_quota_bytes

# 步骤6 启动磁盘监控
- 代码位置 disk_space_monitor.cpp DiskSpaceMonitor::start
- 主要代码逻辑 DiskSpaceMonitor::_adjust_datacache_callback
  - 只有当下面两个配置都为true是 才开启
  - config::datacache_enable
  - config::datacache_auto_adjust_enable
- _update_disk_stats
  - 得出 磁盘总容量 和 可用容量
- _update_cache_stats
  - 获取 Cache已使用字节数 和 容量
- _adjust_spaces_by_disk_usage
  - _max_disk_used_rate 在12块盘中获取 最大磁盘使用率 max_disk_used_rate
  - 当 max_disk_used_rate > config::datacache_disk_high_level (90) 时
  - shrink = true;
  - 当 max_disk_used_rate < config::datacache_disk_low_level （60）时