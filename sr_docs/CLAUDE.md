# 基本介绍
- starrocks 是SR源码根目录
- starrocks/sr_docs  目录是用于 学习总结 SR主要功能
- 所有内容基于的SR版本是：3.3.6

# 目录导航
- `starrocks/sr_docs/harness/index.md` 项目约束入口
- `starrocks/sr_docs/knowledge` 目录是 当前知识入口，按“文件/目录、定位、加载时机”选择相关叶子
- `docs/specs/active/<feature>/`  当前需求列表
- `docs/specs/completed/<feature>/`：通过 Archive 门禁后归档的列表

# 约束
- 一定要最受约束
- sr_docs/harness/index.md

# 证据文件与脱敏
- **原始日志不入库**：`*.log` / `*.INFO`、线程栈 `*.stack` / `*.pstack`、profile dump 等一律不提交；
  确需留存时放在仓库外的归档目录（如 `~/sr_evidence/<feature>/`），并单独申请访问权限。
- **文档只留结论**：正文保留数字与表格；引用处写「原始日志含内网信息，已移出归档」，
  **不得**写成仓库内相对路径，否则会变成悬空引用。
- **小体积证据入库前必须脱敏**（例如建表 DDL、复现 SQL）：
  - 内网 IP → `<node1_ip>` / `<fe_ip>` / `<proxy_ip>`，多个节点用递增编号保留区分度
  - 主机名、集群名 → `node-a` / `node-b` / `node-c`（文件名同样适用）
  - 内网域名与仓库路径 → `<internal-git>/<org>/<repo>`、`<build-workspace>`
  - 账号口令 → `<user>:<password>`；个人目录 → `/Users/<user>`
  - 业务表名 → demo 命名（如 `demo_perf_monitor_agg`）
- **提交前自检**：扫一遍 IP、内部域名、主机名、口令、业务表名五类模式，确认零命中再提交。

# 加载时机
- 遵循该文件信息
- sr_docs/knowledge/index.md
