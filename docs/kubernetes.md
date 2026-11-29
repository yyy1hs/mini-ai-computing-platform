# Kubernetes 演进设计说明（五问与双卡 Job 映射）

本文档基于本仓库实际数据模型（[backend/models.py](../backend/models.py) 中的 `Task` 与 `Node`）与双卡 Job 示例（[k8s/job-example.yaml](../k8s/job-example.yaml)），回答将迷你智算平台接入真实 Kubernetes GPU 集群时的五个核心工程问题。

> **验证范围说明**：本项目无真实 GPU 集群或在线部署要求，[k8s/job-example.yaml](../k8s/job-example.yaml) 仅通过自动化测试（[tests/test_k8s_manifest.py](../tests/test_k8s_manifest.py)）使用 PyYAML 完成了**静态结构与字段断言验证**，未连接真实集群执行 `kubectl apply`。

---

## 0. 总体演进架构图

```mermaid
flowchart LR
    U["用户浏览器 (React Web)"] -->|"POST /api/tasks"| API["迷你智算平台 (FastAPI)"]
    API -->|"1. 事务落库 Task & 固定 Job 名"| DB[("平台数据库")]
    API -->|"2. 幂等创建 batch/v1 Job"| KAPI["Kubernetes API Server"]
    KAPI -->|"3. 创建 Pod (nvidia.com/gpu: N)"| JC["Job Controller"]
    KAPI <-->|"4. 过滤/打分并绑定 spec.nodeName"| SCHED["kube-scheduler"]
    KAPI <-->|"5. Allocate() 分配物理 GPU"| KUBELET["kubelet + NVIDIA Device Plugin"]
    KUBELET -->|"6. 启动 CUDA 容器"| POD["GPU Pod"]
    KAPI -->|"7. List + Watch 增量事件 & 重启对账"| SYNC["状态同步器 (Informer)"]
    SYNC -->|"8. 幂等回写 RUNNING / COMPLETED / FAILED / CANCELED"| DB
```

---

## 1. 一个 Task 如何创建 `batch/v1` Job？

### 1.1 平台字段到 Kubernetes Job 的映射

在当前平台模型 [backend/models.py](../backend/models.py) 中，一条任务包含 `id`、`name`、`required_gpus`、`status`、`node_id`、`created_at`、`updated_at`。接入 Kubernetes 后，字段映射如下：

| 平台 `Task` 字段 | Kubernetes Job 字段 | 说明 |
| --- | --- | --- |
| `Task.id`（自增稳定主键，如 `42`） | `metadata.name: mini-gpu-task-42`、`metadata.labels["platform.mini-gpu.io/task-id"]: "42"` | 用稳定主键构造确定性、符合 DNS-1123 规范的 Job 名称与标签，避免依赖可重复且可能含中文/空格的 `Task.name` |
| `Task.name`（业务展示名） | `metadata.annotations["platform.mini-gpu.io/task-name"]` | 保留原始可读任务名，不受标签字符集限制 |
| `Task.required_gpus`（1～4 整数） | `spec.template.spec.containers[0].resources.{requests,limits}["nvidia.com/gpu"]` | 同时设置等值的 `requests` 与 `limits` |
| 执行绑定字段（演进新增） | `k8s_namespace`、`k8s_job_name`、`k8s_job_uid` | 创建成功后落库保存，作为后续状态同步、防误删与对账的唯一身份锚点 |

### 1.2 创建超时如何按名核对，避免重复提交

调用 Kubernetes API Server 的 `POST /apis/batch/v1/namespaces/<ns>/jobs` 时，网络超时或连接中断**并不代表创建失败**——API Server 可能已经持久化了该 Job 只是响应丢失。如果平台使用随机后缀（如 `generateName`）盲目重试，会产生两个重复占卡的 Job。

幂等创建流程如下：
1. **先落库固定名称**：在本地事务中先生成确定性名称 `job_name = f"mini-gpu-task-{task.id}"` 并保存 `(k8s_namespace, k8s_job_name)`。
2. **携带确定名称提交**：调用 `CreateNamespacedJob(namespace, job_manifest)`。
3. **超时或不确定错误处理**：
   - 调用 `GET /apis/batch/v1/namespaces/<ns>/jobs/{job_name}` 按名查询。
   - 若查到对象且 `metadata.labels["platform.mini-gpu.io/task-id"] == str(task.id)`，说明前一次提交已在集群生效，直接回填 `k8s_job_uid = job.metadata.uid`，不再二次创建。
   - 若返回 `404 NotFound`，确认确实未创建，方可按同一 `job_name` 安全重试。
   - 若重试时收到 `409 AlreadyExists`，同样转为 `GET` 核对标签并回填 `UID`，实现端到端幂等。

---

## 2. GPU 如何声明和分配？

双卡 Job 完整清单见 [k8s/job-example.yaml](../k8s/job-example.yaml)，核心规格如下：
- **单 Pod 执行与不自动重试**：`spec.parallelism: 1`、`spec.completions: 1`、`spec.backoffLimit: 0`、`spec.template.spec.restartPolicy: Never`，与平台“单次提交对应单个任务执行、不隐式多次重试占卡”语义一致。
- **固定版本镜像与验证命令**：`image: nvidia/cuda:12.4.1-base-ubuntu22.04`（显式锁定版本号，避免 `:latest` 漂移），`command: ["nvidia-smi", "-L"]` 列出分配到的两张物理 GPU。
- **扩展资源声明**：`nvidia.com/gpu` 属于 Kubernetes 扩展资源（Extended Resource），必须为整数且不支持超卖，因此在 `resources.requests` 与 `resources.limits` 中同时显式声明为 `2`。

### 集群侧各组件职责链路

1. **宿主机驱动与容器运行时工具链（NVIDIA Driver + NVIDIA Container Toolkit）**：驱动负责宿主机内核态 GPU 管理；Container Toolkit 配置 `containerd`/CRI hook，使容器在启动时能挂载宿主机 GPU 设备文件与用户态库。
2. **NVIDIA Device Plugin（DaemonSet）**：运行在每个 GPU 节点上，发现本机可用 GPU 列表，并通过 kubelet 的 Device Plugin gRPC 接口注册 `nvidia.com/gpu` 资源及健康状态。
3. **Node `Allocatable` 上报（kubelet → API Server）**：kubelet 将插件上报的 GPU 数量写入节点对象的 `status.capacity["nvidia.com/gpu"]` 与 `status.allocatable["nvidia.com/gpu"]`。
4. **节点选择（`kube-scheduler`）**：监听到未绑定节点的 Pending Pod 后，根据节点当前剩余可分配 `nvidia.com/gpu >= 2`、污点容忍（Taints/Tolerations）、节点亲和性等条件过滤并打分，选中目标节点后写入 `Pod.spec.nodeName`（完成 Binding）。
5. **设备分配与容器挂载（kubelet + Device Plugin `Allocate()`）**：目标节点的 kubelet 监听到绑定给自己的 Pod，调用本机 Device Plugin 的 `Allocate()` RPC 获取具体两张 GPU 的设备路径/UUID 与环境变量（如 `NVIDIA_VISIBLE_DEVICES`），再交给容器运行时注入到容器内。

---

## 3. Pod 长期 Pending 怎样查？

以下排查命令均可替换 `<NAMESPACE>`、`<JOB_NAME>`、`<POD_NAME>`、`<NODE_NAME>`：

### 第一步：查 Job 事件与是否已生成 Pod

```bash
kubectl -n <NAMESPACE> describe job <JOB_NAME>
kubectl -n <NAMESPACE> get pods -l job-name=<JOB_NAME> -o wide
```

- **如果根本没有生成 Pod**：重点看 `describe job` 的 `Events`，常见原因为 Namespace `ResourceQuota` 超限、`LimitRange` 拒绝、ServiceAccount/RBAC 权限不足或准入 Webhook 拦截，需先修复配额或权限后再看 Job Controller 重新创建 Pod。

### 第二步：看 Pod 是否已经分配节点（`NODE` 列 / `spec.nodeName`）

```bash
kubectl -n <NAMESPACE> describe pod <POD_NAME>
kubectl -n <NAMESPACE> get pod <POD_NAME> -o jsonpath='{.spec.nodeName}{"\n"}'
```

按是否已分配节点分三类典型故障判断：

| 故障类型 | `spec.nodeName` | `describe pod` 典型观察信号 | 下一步排查命令与处理 |
| --- | --- | --- | --- |
| **1. GPU/资源不足** | **为空**（未调度） | `Events` 出现 `FailedScheduling: 0/N nodes are available: ... Insufficient nvidia.com/gpu` | 运行 `kubectl describe node <NODE_NAME>` 对比 `Allocatable` 与 `Allocated resources`；检查 `kubectl -n kube-system get pods -l name=nvidia-device-plugin-ds` 确认设备插件正常；决定等待释放、缩减申请卡数或扩容 GPU 节点。 |
| **2. 污点或亲和性不匹配** | **为空**（未调度） | `Events` 出现 `had untolerated taint {nvidia.com/gpu: NoSchedule}` 或 `didn't match Pod's node affinity/selector` | 运行 `kubectl get node <NODE_NAME> -o jsonpath='{.spec.taints}{"\n"}'` 与 `kubectl get node <NODE_NAME> --show-labels`，核对并在 Job Pod 模板中补齐对应的 `tolerations` 或修正 `nodeSelector`/`affinity`。 |
| **3. 镜像拉取失败** | **非空**（已落到节点） | Pod 状态为 `ImagePullBackOff` / `ErrImagePull`（或长时间停在 `ContainerCreating`/`Pending` 拉取大镜像），`Events` 出现 `Failed to pull image ... unauthorized / manifest unknown / i/o timeout` | 核对镜像仓库地址与固定 tag 是否存在；私有仓库检查 `kubectl -n <NAMESPACE> get secret` 与 `imagePullSecrets`；在目标节点或网络侧排查镜像源连通性与代理配置。 |

---

## 4. 怎样回写任务真实状态？

### 4.1 同步机制：List + Watch（Informer 模式）与对账

不能只靠单次创建响应或简单短轮询回写状态，生产做法应采用 Kubernetes Informer（**List + Watch**）：
1. **初始全量 List + 持续 Watch**：先 `List` 带标签 `app.kubernetes.io/managed-by=mini-ai-computing-platform` 的所有 Job（及相关 Pod），记录列表 `resourceVersion`，随后从此 `resourceVersion` 开始 `Watch` 增量事件流。
2. **断线重连与 `410 Gone` 降级**：Watch 连接断开时从最近 `resourceVersion` 重连；若收到 `410 Expired / Gone`（事件历史已过期），自动触发一次全量 `List` 刷新本地缓存再重建 Watch。
3. **重复与乱序事件幂等处理**：状态回写以 `(task_id, k8s_job_uid)` 校验对象身份，并遵循状态机单调性（终态不可被滞后的 `RUNNING` 或 `QUEUED` 事件回退覆盖），重复送达相同事件直接幂等跳过。
4. **平台重启全量对账（Reconcile）**：平台进程重启后，启动阶段对比数据库中所有非终态任务与集群 `List` 得到的真实 Job/Pod 列表，补齐停服期间发生的状态变迁。

### 4.2 真实信号到平台状态的映射与未来扩展

| 集群运行信号 | 当前/演进状态映射 | 处理细节 |
| --- | --- | --- |
| Pod 尚未调度或容器未启动 | `QUEUED`（可细分为 `PENDING`） | 保持等待，记录最新调度事件供前端展示 |
| Pod `status.phase == Running` 且业务容器已启动 | `RUNNING` | 回填真实运行节点名 `pod.spec.nodeName` |
| Job `status.conditions` 含 `type=Complete, status=True` | `COMPLETED` | 终态，记录完成时间 |
| Job `status.conditions` 含 `type=Failed, status=True`（或容器非零退出、OOMKilled） | **`FAILED`（未来新增终态）** | 当前模拟平台仅有手工 `COMPLETED` 与 `CANCELED`，接入 K8s 必须新增 `FAILED`（以及可选的 `CANCELING`、`UNKNOWN`/`LOST`）并记录退出码与失败原因，避免把业务失败混同为用户取消 |
| 用户点击取消（`POST /api/tasks/{id}/cancel`） | `CANCELED`（可选过渡态 `CANCELING`） | 平台先标记取消意图，调用 `DeleteNamespacedJob(..., propagationPolicy="Background" | "Foreground")` 清理 Pod，确认对象进入删除或终止后落库为 `CANCELED` |
| 数据库为非终态，但对账时集群中已查无此 Job（人工误删或 TTL 提前清理） | 标记为 `FAILED`（或 `LOST`）并注明 `K8S_JOB_NOT_FOUND` | 防止任务永久滞留在 `RUNNING` 或 `QUEUED`；同时建议保留一定 `ttlSecondsAfterFinished` 或在终态确认后再清理 Job |

---

## 5. 平台模拟调度和 Kubernetes Scheduler 各负责什么？

在当前单机演示版中，`backend/service.py` 内的 `SchedulerService` 同时承担了任务排队、节点容量推导和 Best Fit 选节点；但在接入真实 Kubernetes 集群时，必须明确拆清控制面边界：

| 层次 | 负责组件 | 核心职责 |
| --- | --- | --- |
| **业务控制面** | 迷你智算平台（FastAPI + DB） | 任务准入与参数校验、租户配额/优先级排队策略、生成并幂等提交 `batch/v1` Job、保存 `namespace/name/UID` 映射、Watch/对账回写状态、向用户提供取消与审计界面 |
| **集群调度与执行面** | `kube-scheduler` + `kubelet` + NVIDIA Device Plugin | 实时感知全集群所有节点资源/健康/污点/拓扑、为 Pod 选择目标节点、分配具体物理 GPU 设备并管理容器生命周期 |

### 为什么本地容量表不能再做第二次分配？

在真实 Kubernetes 模式下，**平台绝对不应继续用本地 SQLite 容量表替 Pod 预选节点（例如硬写 `spec.nodeName`）**：
1. **双大脑资源分裂（Split-Brain）**：集群里通常还运行着其他命名空间的作业、系统 DaemonSet 或手动提交的 Pod，节点也可能随时 `NotReady` / `Cordoned` / GPU 硬件掉卡。平台本地数据库无法掌握集群全量实时容量，二次分配必然与真实剩余卡数脱节。
2. **绕过 Kubernetes 调度器校验**：直接指定 `spec.nodeName` 会跳过 `kube-scheduler` 的所有过滤规则（资源检查、污点容忍、亲和性、拓扑约束），导致 Pod 被绑到不可运行的节点上直接失败或超卖。
3. **死锁与利用率下降**：平台误判某节点已满而拒绝下发，或误判某节点空闲而强绑，都会造成假排队或调度抖动。

因此，演进到 Kubernetes 后，应将当前 `SchedulerService` 抽象为可插拔的 `ExecutionBackend`：本地演示模式使用 `LocalSimulatedBackend`（Best Fit + SQLite 事务）；真实集群模式切换为 `KubernetesJobBackend`，平台只管业务准入与状态跟踪，节点选择与物理卡分配完全交由 Kubernetes Scheduler 与 Device Plugin。
