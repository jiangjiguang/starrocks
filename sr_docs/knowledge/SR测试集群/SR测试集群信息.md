'root':test> show frontends;
+----------------------------------+--------------+-------------+----------+-----------+---------+--------+------------+------+-------+-------------------+---------------------+----------+--------+---------------------+-------------------+
| Name                             | IP           | EditLogPort | HttpPort | QueryPort | RpcPort | Role   | ClusterId  | Join | Alive | ReplayedJournalId | LastHeartbeat       | IsHelper | ErrMsg | StartTime           | Version           |
+----------------------------------+--------------+-------------+----------+-----------+---------+--------+------------+------+-------+-------------------+---------------------+----------+--------+---------------------+-------------------+
| <test_fe_ip>_12810_1741056590929 | <test_fe_ip> | 12810       | 9810     | 11810     | 10810   | LEADER | 1629345097 | true | true  | 16756731          | 2026-11-16 16:21:35 | true     |        | 2026-11-16 16:13:06 | 3.3.6-106-7050d89 |
+----------------------------------+--------------+-------------+----------+-----------+---------+--------+------------+------+-------+-------------------+---------------------+----------+--------+---------------------+-------------------+
1 row in set (0.01 sec)

'root':(none)> show backends \G
*************************** 1. row ***************************
BackendId: 38124
IP: <test_be_ip1>
HeartbeatPort: 15810
BePort: 13810
HttpPort: 14810
BrpcPort: 16810
LastStartTime: 2026-11-16 18:34:50
LastHeartbeat: 2026-11-16 18:37:00
Alive: true
SystemDecommissioned: false
ClusterDecommissioned: false
TabletNum: 7536
DataUsedCapacity: 1.804 MB
AvailCapacity: 38.772 TB
TotalCapacity: 41.897 TB
UsedPct: 7.46 %
MaxDiskUsedPct: 35.15 %
ErrMsg:
Version: 3.3.6-106-7050d89
Status: {"lastSuccessReportTabletsTime":"2026-11-16 18:34:51"}
DataTotalCapacity: 38.772 TB
DataUsedPct: 0.00 %
CpuCores: 48
MemLimit: 101.250GB
NumRunningQueries: 0
MemUsedPct: 0.28 %
CpuUsedPct: 0.0 %
DataCacheMetrics: Status: Normal, DiskUsage: 12.3GB/20.8TB, MemUsage: 0B/0B
Location:
StatusCode: OK
*************************** 2. row ***************************
BackendId: 38009
IP: <test_be_ip2>
HeartbeatPort: 15810
BePort: 13810
HttpPort: 14810
BrpcPort: 16810
LastStartTime: 2026-11-16 18:33:35
LastHeartbeat: 2026-11-16 18:37:00
Alive: true
SystemDecommissioned: false
ClusterDecommissioned: false
TabletNum: 7536
DataUsedCapacity: 1.804 MB
AvailCapacity: 40.222 TB
TotalCapacity: 41.897 TB
UsedPct: 4.00 %
MaxDiskUsedPct: 32.77 %
ErrMsg:
Version: 3.3.6-106-7050d89
Status: {"lastSuccessReportTabletsTime":"2026-11-16 18:33:36"}
DataTotalCapacity: 40.222 TB
DataUsedPct: 0.00 %
CpuCores: 48
MemLimit: 101.250GB
NumRunningQueries: 0
MemUsedPct: 0.30 %
CpuUsedPct: 0.0 %
DataCacheMetrics: Status: Normal, DiskUsage: 17.5GB/22.1TB, MemUsage: 0B/0B
Location:
StatusCode: OK
*************************** 3. row ***************************
BackendId: 10002
IP: <test_fe_ip>
HeartbeatPort: 15810
BePort: 13810
HttpPort: 14810
BrpcPort: 16810
LastStartTime: 2026-11-16 18:31:55
LastHeartbeat: 2026-11-16 18:37:00
Alive: true
SystemDecommissioned: false
ClusterDecommissioned: false
TabletNum: 7536
DataUsedCapacity: 1.804 MB
AvailCapacity: 38.857 TB
TotalCapacity: 41.897 TB
UsedPct: 7.26 %
MaxDiskUsedPct: 38.13 %
ErrMsg:
Version: 3.3.6-106-7050d89
Status: {"lastSuccessReportTabletsTime":"2026-11-16 18:31:56"}
DataTotalCapacity: 38.857 TB
DataUsedPct: 0.00 %
CpuCores: 48
MemLimit: 101.250GB
NumRunningQueries: 0
MemUsedPct: 0.26 %
CpuUsedPct: 0.0 %
DataCacheMetrics: Status: Normal, DiskUsage: 2.5GB/19.6TB, MemUsage: 0B/0B
Location:
StatusCode: OK
3 rows in set (0.01 sec)