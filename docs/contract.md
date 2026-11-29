# Mini AI Computing Platform 契约文档（Contract）

本文档固化迷你智算平台的领域模型、调度规则、事务边界、HTTP 接口契约与金标准验收基线，作为后端实现、前端联调与自动化测试的唯一依据。

## 1. 集群节点与资源口径

- 预置两台固定计算节点（重复启动时幂等初始化，不覆盖已有任务）：
  - `node-a`：`total_gpus = 4`
  - `node-b`：`total_gpus = 2`
- **单节点独占约束**：一份任务只能分配到单台节点，不允许跨节点拆卡（例如两台节点各余 2 卡时，3 卡任务必须排队）。
- **用量推导公式**：节点已用卡数不单独维护可变计数器，始终由该节点当前 `status == 'RUNNING'` 的任务 `required_gpus` 之和推导：
  - `used_gpus = SUM(task.required_gpus WHERE task.node_id = node.id AND task.status = 'RUNNING')`
  - `available_gpus = total_gpus - used_gpus`

## 2. 任务状态机（四态）

| 状态 | 含义 | 允许动作 | 转移目标 | 节点字段约束 |
| --- | --- | --- | --- | --- |
| `QUEUED` | 已入队等待调度 | 调度器自动分配 / `cancel` | `RUNNING` / `CANCELLED` | `node_id` 必须为空（`NULL`） |
| `RUNNING` | 正在某节点运行并占卡 | `complete` / `cancel` | `COMPLETED` / `CANCELLED` | `node_id` 非空，指向运行节点 |
| `COMPLETED` | 已正常完成（终态） | 无（任何操作返回 `409`） | 不可变 | 保留历史 `node_id`，不计入已用卡数 |
| `CANCELLED` | 已取消（终态） | 无（任何操作返回 `409`） | 不可变 | 排队取消为 `NULL`，运行取消保留历史 `node_id`，均不计入已用卡数 |

- 任务名称允许重复，所有操作一律通过自增整数 `id` 定位。
- 非法状态转移（如对 `QUEUED` 执行 `complete`、对终态重复 `complete` 或 `cancel`、交叉操作）统一返回 `409 Conflict` 且不改变数据库状态与资源余量。

## 3. 输入校验规则

- `name`：字符串，去除首尾空白（`strip()`）后长度必须为 `1～80` 字符；空字符串、纯空白、超长或缺失均返回 `422`。落库值为去除首尾空白后的名称。
- `required_gpus`：仅接收 JSON 严格整数，取值范围 `1～4`；拒绝布尔值（`true`/`false`）、浮点数（`2.0`/`1.5`）、字符串（`"2"`）、`0`、负数及大于 `4` 的值，均返回 `422`。被拒绝的请求不得写入任何任务记录。

## 4. 调度算法：允许回填 + Best Fit + 节点名平局

1. **统一先入队**：所有合法新任务创建时先以 `status = 'QUEUED'`、`node_id = NULL` 落库并获取自增 `id`。
2. **有序扫描与允许回填（Backfill）**：队列扫描按 `id` 升序遍历所有 `QUEUED` 任务；若某任务当前无节点能满足其 `required_gpus`，**跳过该任务**继续尝试后续任务（避免大任务阻塞小任务）。
3. **Best Fit 节点选择**：在所有满足 `available_gpus >= task.required_gpus` 的候选节点中，选择分配后余量 `available_gpus - task.required_gpus` 最小的节点，以减少大节点碎片。
4. **平局规则**：若多个节点分配后余量相同，按节点名升序选择（如 `node-a` 优先于 `node-b`）。
5. **同轮实时扣减**：每成功放入一个任务即将其更新为 `RUNNING`、绑定 `node_id`，并在本轮扫描的内存余量表中立即扣减该节点可用卡数。

## 5. 事务边界、锁与持久化

- **持久化**：文件型 SQLite + SQLAlchemy 2 同步引擎，开启 `PRAGMA foreign_keys = ON`。
- **DB_PATH 解析优先级**：
  1. `create_app(db_path=...)` 显式入参
  2. 环境变量 `DB_PATH`
  3. 默认仓库内 `<repo_root>/var/platform.db`
  - 自动创建数据库文件的父目录；使用相同 `DB_PATH` 重启必须完整恢复既有任务与节点占用。
- **并发控制（单机单进程边界）**：
  - 服务层实例持有一把进程级非重入 `threading.Lock` 与 `sessionmaker`。
  - 所有写入口（`submit` / `complete` / `cancel`）先获取锁，在锁内开启独立 Session 事务，完成状态检查、写库、`flush`、调用内部队列重调度（复用同一 Session、不重复加锁），直到 `commit` 或 `rollback` 完成后才释放锁。
  - 生产运行限定单 worker（`--workers 1`），多 worker 场景的局限性在文档中明确说明。

## 6. HTTP API 契约与状态码

| 方法与路径 | 功能 | 成功状态码 | 错误状态码 |
| --- | --- | --- | --- |
| `GET /api/health` | 健康检查 | `200` | - |
| `POST /api/tasks` | 提交任务并即时调度 | `201`（含进入 `QUEUED`） | `422`（非法输入） |
| `GET /api/tasks` | 任务列表（`id` 降序，支持可选 `?status=`） | `200` | `422`（非法状态过滤值） |
| `GET /api/tasks/{id}` | 查询单个任务详情 | `200` | `404`（不存在） |
| `POST /api/tasks/{id}/complete` | 完成运行中任务并触发重调度 | `200` | `404` / `409` |
| `POST /api/tasks/{id}/cancel` | 取消运行中或排队中任务（运行中取消触发重调度） | `200` | `404` / `409` |
| `GET /api/nodes` | 节点列表（按 `name` 升序，含空闲节点） | `200` | - |

响应字段约定：
- **Task**：`id`, `name`, `required_gpus`, `status`, `node_id`, `node_name`, `created_at`, `updated_at`
- **Node**：`id`, `name`, `total_gpus`, `used_gpus`, `available_gpus`

## 7. 金标准场景：`4 → 2 → 1`

在空库（`node-a` 可用 4，`node-b` 可用 2）上依次执行：
1. 提交 4 卡任务 T1 → `201`，`RUNNING @ node-a`；余量 `node-a=0, node-b=2`。
2. 提交 2 卡任务 T2 → `201`，`RUNNING @ node-b`；余量 `node-a=0, node-b=0`。
3. 提交 1 卡任务 T3 → `201`，`QUEUED`，`node_id=null`；余量 `node-a=0, node-b=0`。
4. 完成 T1（`POST /api/tasks/{T1}/complete`）→ `200`，T1 变为 `COMPLETED`，同一事务内 T3 自动补位为 `RUNNING @ node-a`；余量 `node-a=3, node-b=0`。
5. 重复完成 T1 → `409`，状态与余量不变，仍为 `node-a=3, node-b=0`。
6. 取消 T3（`POST /api/tasks/{T3}/cancel`）→ `200`，T3 变为 `CANCELLED`；余量 `node-a=4, node-b=0`。
7. 重复取消 T3 → `409`，状态与余量不变，仍为 `node-a=4, node-b=0`。
