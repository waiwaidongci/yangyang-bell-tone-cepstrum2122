# 青铜展陈铃复制件录音复听

迁州民艺馆复制件工坊的三位清样员和一位录音技师的纯后端工作流。展陈用青铜铃复制件出库前按锤头录一段衰减。原流程只看谱峰截图，增益变化会影响人工读数，同批试敲重复安排，音色漂移与录音过弱也需分流。交接释放后的倒谱向量、各款参考铃的距离与按同款锤头校准组批处理的听音清单。

## 本机启动

```bash
cp .env.example .env
python3 -c 'import pathlib,secrets; p=pathlib.Path(".env"); s=p.read_text(); p.write_text(s.replace("replace-with-a-random-string-of-32-or-more-characters",secrets.token_hex(32))); p.chmod(0o600)'
docker compose up -d --build --wait
curl --fail http://127.0.0.1:18323/healthz
curl --fail http://127.0.0.1:18323/api/workflow
```

直接访问 API 使用端口 19323，通过网关使用 18323，PostgreSQL 映射至 17823。所有对外端口绑定到回环地址。`/openapi.json` 提供请求与响应结构。Redis、PostgreSQL、API、后台作业和 Nginx 网关各自带健康检查。

首次启动会按 `SEED_DEMO=true` 准备 `qianzhou-bronze-chime-c11.json` 的合成观测及三种角色。可在容器里执行 `docker compose exec -T backend python -m scripts.seed_demo` 重跑装载。密码 `Local-bell-2026!` 仅供本地演示。非演示部署应设置独立的 `JWT_SECRET` 和 `POSTGRES_PASSWORD`，禁用 `SEED_DEMO`，并按部署环境配置 TLS。手工清理使用 `docker compose down`。只有明确要清除本地数据时才加 `-v`。

| 用户 | 角色权限 |
|---|---|
| analyst | 导入观测、提交计算、浏览并下载已发布产物 |
| reviewer | 审核门槛、记录最终结论、读取审计、下载已发布产物 |
| reader | 查看观测、运行摘要和已发布产物 |

## 按班次交接

1. 分析员在 08:30 从 `POST /api/auth/login` 获得令牌。
2. 值班员通过 `GET /api/bronze-replica-chime-windows` 定位 `qianzhou-bronze-chime-c11.json`。自有批次通过 `POST /api/bronze-replica-chime-windows` 以名称和 JSON 行导入。
3. 通过 `POST /api/runs` 提交 `dataset_id` 及可选 `parameters`。重复请求复用 `Idempotency-Key`。
4. 运行从 `queued` 进入 `running`，最终保存 `succeeded` 或 `failed`。使用 `GET /api/runs/{id}` 获取结果。该结果的 `handoff.review_ids` 列出待复核项。
5. 审核员检查 实倒谱短窗特征 指标 `reference_holdout_accuracy`。门槛为 ≥ 0.85，低质量输出只能拒绝。
6. 审核员向 `PUT /api/runs/{id}/review` 写入 `approve` 或 `reject` 及说明。
7. 下游从 `GET /api/runs/{id}/release` 取带输入 SHA-256 的发布清单，并从同前缀的 `release.csv` 获取观测级或特征级交付。

登录请求样例

```bash
curl --fail http://127.0.0.1:18323/api/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"username":"analyst","password":"Local-bell-2026!"}'
```

后续请求需提供 `Authorization: Bearer <access_token>`。读接口使用 `limit`、`offset` 分页。数据名称在同一工程内唯一，重复上传相同内容返回同一批次 ID。

## 容量约束交接

审批通过后，`GET /api/runs/{id}/release/bell-listening-cards?capacity=5` 生成本班次计划。
容量接受 0–500 的整数。容量为 0 时交接项为空，同时保留本批的需求摘要。下游可用返回的输入 SHA-256 定位源批次。

在采样率 3200 Hz 的校准短窗内录下 32 个幅值点。先移除直流和统一 RMS，乘积谱幅底设为最大幅的 0.0001，然后对幅谱取自然对数和逆实 FFT 得到实倒谱。直流倒谱项丢弃，保留一到指定上限的项，移除录音增益影响。用每型参考铃的非留出整件录音定义向量中心，给另一件参考铃所有录音对照最近中心。录音过弱时不强行生成倒谱。复制件距离应供比对音色提示，异常不由本系统替代听音判定。

录音技师在 11:30 接收需重录或复听的箱号。每个时段设置一款铃和一把锤头做参考录音，同一设置一次听两件，按最严重的录音问题排序，同一件跨锤头的重复录音只留一个。复听动作区分弱信号重录和参考音色差距复核。

样例采用 3 款、9 件参考和 42 件复制件的合成信号。比对同一段乘正增益前后的非零倒谱系数，对照弱信号退回值，再核对整参考件隔离和同一件不会占用两次复听。

## 观测与算法

每行均需提供批次内唯一的 `id`。范围、参数默认值和错误由 `/api/workflow` 与 API 共同约束。

| 字段 | 输入范围 |
|---|---|
| `profile` | 类别字符串 |
| `bell` | 类别字符串 |
| `striker` | 类别字符串 |
| `reading_kind` | 类别字符串 |
| `x01` | -3–3 |
| `x02` | -3–3 |
| `x03` | -3–3 |
| `x04` | -3–3 |
| `x05` | -3–3 |
| `x06` | -3–3 |
| `x07` | -3–3 |
| `x08` | -3–3 |
| `x09` | -3–3 |
| `x10` | -3–3 |
| `x11` | -3–3 |
| `x12` | -3–3 |
| `x13` | -3–3 |
| `x14` | -3–3 |
| `x15` | -3–3 |
| `x16` | -3–3 |
| `x17` | -3–3 |
| `x18` | -3–3 |
| `x19` | -3–3 |
| `x20` | -3–3 |
| `x21` | -3–3 |
| `x22` | -3–3 |
| `x23` | -3–3 |
| `x24` | -3–3 |
| `x25` | -3–3 |
| `x26` | -3–3 |
| `x27` | -3–3 |
| `x28` | -3–3 |
| `x29` | -3–3 |
| `x30` | -3–3 |
| `x31` | -3–3 |
| `x32` | -3–3 |

调优字段为 `cepstral_terms`。可查阅 `backend/src/domain/algorithm.py` 中的拟合、指标和导出字段。`fixture.py` 固定模拟数据随机种子，作业保存输入哈希及算法参数。演示数据用于验证代码和交接流程，门槛为该模拟团队的验收设置。

## 源码

- `backend/src/domain/` 定义观测、算法、复核门槛和样本。
- `backend/src/routes/`、`schemas/`、`services/`、`models/` 分别处理 HTTP、数据结构、业务和查询。
- `backend/src/worker.py` 执行后台任务。PostgreSQL 保存队列和领取租约，Redis 加速唤醒并执行请求配额。
- `backend/migrations/` 保存数据库约束。角色、作业状态及审核枚举同时见 `backend/src/enums.py`。

本地开发使用 Python 3.11.2，容器构建时验证补丁版本。安装 `backend/requirements.txt` 并设置 `DATABASE_URL`、`REDIS_URL`、`JWT_SECRET` 后，在 `backend/` 执行 `uvicorn src.app:app` 及 `python -m src.worker`。也可以直接通过 Compose 验证完整工作流。

License: MIT
