# SOP 复盘数据包异步导出（S6-SOPR-007）

会员空间平台的 SOP 复盘数据包异步导出服务：提交导出任务后由后台 worker 生成文件，
支持 **xlsx（4 个工作表）** 与 **csv（4 个文件打成一个 zip）**，下载链接 24 小时过期。

- Python 3.11 · FastAPI · SQLAlchemy 2 · Alembic · openpyxl · Redis
- 不依赖任何云厂商 SDK：S3 预签名用标准库 SigV4 实现，队列用 redis-py
- 对象存储的**桶名与访问凭证只从环境变量读取**，代码与仓库中没有任何真值

## 1. 快速开始（本地）

```bash
python -m venv .venv
.venv\Scripts\activate            # Linux/macOS: source .venv/bin/activate
pip install -r requirements.txt
python scripts/generate_sample.py   # 重新生成 samples/ 下的样例文件
pytest -q                           # 90 条用例
uvicorn app.main:app --reload       # http://127.0.0.1:8000/docs
```

启动前必须设置 `SOP_EXPORT_SIGNING_SECRET`（至少 32 字符，无默认值）：

```bash
python -c "import secrets; print(secrets.token_urlsafe(32))"   # 生成一个
set SOP_EXPORT_SIGNING_SECRET=<上一步的值>                      # PowerShell；bash 用 export
```

默认配置是 SQLite 内存库 + 本地目录存储 + 内存队列（任务只入队、不执行，便于测试断言）。
本地想直接看到文件生成，用进程内队列：

```bash
$env:SOP_EXPORT_QUEUE="inline"; uvicorn app.main:app --reload
```

提交一个任务（身份头由网关/S2-IAM 注入，见第 7 节）：

```bash
curl -s -X POST http://127.0.0.1:8000/api/sop-review/exports ^
  -H "Content-Type: application/json" ^
  -H "X-User-Id: user-001" -H "X-Org-Id: org-fictional-001" -H "X-Roles: sop_reviewer" ^
  -d "{\"template_id\":\"tpl-0001\",\"from\":\"2026-11-01T00:00:00\",\"to\":\"2026-12-01T00:00:00\",\"format\":\"xlsx\"}"
```

## 2. API 契约

### POST /api/sop-review/exports

| 字段 | 必填 | 说明 |
| --- | --- | --- |
| `template_id` | 是 | SOP 模板 ID；缺失/空白返回 **422** |
| `version_no` | 否 | 模板版本号；不传则导出该模板全部版本 |
| `from` / `to` | 是 | 统计起止时间（ISO 8601）；`from > to` 返回 422 |
| `format` | 否 | `xlsx`（默认）或 `csv`；其它值返回 422 |

成功返回 **202**：`export_id`、`status=queued`、`estimated_rows`、`row_limit`、`status_url`。
提交前用 COUNT 预估四张表的总行数；**超过 50000 行直接 422**（`EXPORT_TOO_LARGE`，
消息提示缩小时间范围），不建任务、不占并发席位。

### GET /api/sop-review/exports/{export_id}

返回 `status` ∈ `queued / running / done / failed`，以及：

- 失败时：`failure_code`、`failure_reason`、`download_url=null`；
- 成功时：`file_name`、`file_size_bytes`、`rows`、`download_url`、`download_expires_at`、
  `download_expires_in_seconds`、`download_expired`；
- 链接以**任务完成时刻 + 24 小时**为固定到期点，重复查询只减少剩余秒数、不续期；
  到期后 `download_url=null`、`download_expired=true`，旧链接直接返回 **410**。

### GET /api/sop-review/exports/download

仅本地存储后端使用的签名下载入口。令牌形如
`?key=…&exp=…&org_id=…&site_id=…&sig=…`，HMAC 签名范围是
`object_key + exp + org_id + site_id`（`object_key = exports/{export_id}/{file_name}`，因此绑定导出单、租户与过期时间）：**先按 key 查任务归属，再验签**，因此即使拿到别的租户的
正确签名，服务层也会以 403 `EXPORT_FORBIDDEN` 拒绝；签名被改 403
`DOWNLOAD_LINK_INVALID`，exp 过期 410 `DOWNLOAD_LINK_EXPIRED`。响应固定带
`Content-Disposition: attachment; filename="…"; filename*=UTF-8''…`（回退名只留
`[A-Za-z0-9._-]`，CR/LF/引号不会进入头）、`X-Content-Type-Options: nosniff`、
`Content-Security-Policy: default-src 'none'; sandbox`、`Cache-Control: private, no-store`。
生产用 S3 时下载直连对象存储的预签名 URL，不经过本服务；下载链接是不记名能力令牌，
24 小时内可重放是其语义，因此服务不缓存、不让浏览器内联渲染。

错误码：401 缺身份头、403 无权限/签名错、404 任务不存在、410 链接过期、
422 参数或行数超限、429 并发超限（带 `Retry-After: 30`）。

## 3. 导出内容

四张表的中文列名集中定义在 `app/export/columns.py`，xlsx 与 csv 共用同一份定义。

| 工作表 / csv | 列 |
| --- | --- |
| 概览 | 模板编号、模板名称、版本号、实例总数、完成实例数、超时实例数、跳过步骤数、平均完成时长(分钟)、超时率(%) |
| 步骤明细 | 实例ID、模板编号、模板名称、步骤序号、步骤名称、负责人角色、状态、开始时间、结束时间、耗时(分钟)、是否超时、是否跳过 |
| 跳过原因分布 | 跳过原因、次数、占比(%)、涉及实例数 |
| 超时实例清单 | 实例ID、会所、负责人角色、超时步骤、超时分钟数 |

- xlsx：数值列写成真正的数值单元格（`#,##0` / `#,##0.00`），Excel 里可直接 SUM；
- csv：4 个同名 csv（`概览.csv` 等）打成 zip，utf-8-sig 编码（Excel 双击不乱码），
  数值列写纯数字文本；
- **字节确定**：文档属性 `created/modified` 固定为 2026-01-01、zip 条目时间戳固定为 1980-01-01，xlsx 保存后统一经 `normalize_zip` 重打包；同一数据集重复导出的 xlsx / csv zip 的 sha256 完全一致（见 `docs/evidence/determinism.txt`）；
- 行数口径 = 四张表数据行数之和（不含表头），与 50000 行上限同一口径；
- 导出白名单**不包含**会员手机号、证件号等字段；源表 `sop_instances` 里故意保留
  虚构的 `member_phone` / `member_id_card`，用来证明「有敏感列可选但没选」。

## 4. 并发与限额语义

- 同一用户同时最多 **2 个进行中任务**（`queued` + `running`），第 3 个返回 **429**
  `TOO_MANY_CONCURRENT_EXPORTS`；
- 双保险：数据库按状态计数是权威口径（重启/宕机后仍正确），Redis/Memory 计数器
  是并发提交的快速路径；任务结束在 `finally` 释放席位；
- 执行期再判一次行数（提交与执行之间数据可能增长），超限置 `failed`，
  `failure_code=EXPORT_TOO_LARGE_AT_RUN`，不写对象存储、不产生下载链接。

## 5. 生产配置

所有配置只从环境变量读取。`.env.example` 是模板，仅含占位符，**不要提交真值**。

### 5.1 对象存储（S3 兼容，客户自有）

| 环境变量 | 说明 |
| --- | --- |
| `SOP_EXPORT_STORAGE` | `s3`（生产）或 `local`（开发/测试） |
| `SOP_EXPORT_BUCKET` | 桶名，例如 `<bucket>` |
| `SOP_EXPORT_S3_ENDPOINT` | 例如 `https://<endpoint>` |
| `SOP_EXPORT_S3_REGION` | 区域，例如 `<region>` |
| `SOP_EXPORT_S3_ACCESS_KEY` | 访问凭证 AK，例如 `<credentials>` |
| `SOP_EXPORT_S3_SECRET_KEY` | 访问凭证 SK，例如 `<credentials>` |
| `SOP_EXPORT_S3_ADDRESSING` | `path`（默认，MinIO 等）或 `virtual` |

缺少桶名或凭证时启动直接抛 `ConfigError`（不会静默用默认桶）。
服务只生成**预签名 GET URL**（SigV4，`X-Amz-Expires=86400`），不代理文件流量；
桶保持私有，访问靠签名。若走 CDN/反代，把 `SOP_EXPORT_PUBLIC_BASE_URL` 设为对外地址。

### 5.2 队列（Redis）

| 环境变量 | 说明 |
| --- | --- |
| `SOP_EXPORT_QUEUE` | `redis`（生产）/ `inline`（仅开发）/ `memory`（测试） |
| `SOP_EXPORT_REDIS_URL` 或 `REDIS_URL` | 例如 `redis://:<password>@<host>:6379/0` |
| `SOP_EXPORT_QUEUE_KEY` | 默认 `sop:export:queue` |

接口进程 `LPUSH` 入队，worker 独立进程 `BRPOP` 消费：

```bash
SOP_EXPORT_QUEUE=redis python -m app.export.worker
```

任务状态以数据库为准：worker 崩溃时任务仍是 `queued`，重启后继续消费；
可水平起多个 worker（同一队列竞争消费）。生产部署建议 worker 用 systemd/容器常驻，
与 API 共用同一数据库与对象存储配置。

### 5.3 其它

| 环境变量 | 默认 | 说明 |
| --- | --- | --- |
| `SOP_EXPORT_DATABASE_URL` / `DATABASE_URL` | `sqlite+pysqlite:///:memory:` | 本地默认 SQLite；CI/验收用 PostgreSQL 16（pgvector）+ Alembic 建表，见 `docs/evidence/alembic-postgresql16-head.txt` |
| `SOP_EXPORT_SIGNING_SECRET` | **必填**（无默认值） | 下载链接签名密钥，至少 32 字符；缺失或过短启动直接抛 `ConfigError`。生成：`python -c "import secrets; print(secrets.token_urlsafe(32))"` |
| `SOP_EXPORT_PUBLIC_BASE_URL` | `http://127.0.0.1:8000` | 拼接下载链接 |
| `SOP_EXPORT_LINK_TTL_SECONDS` | `86400` | 下载链接有效期（24 小时） |
| `SOP_EXPORT_ROW_LIMIT` | `50000` | 单次导出行数上限 |
| `SOP_EXPORT_MAX_ACTIVE_JOBS` | `2` | 每用户并行任务上限 |

## 6. 目录结构

```
app/
  api/exports.py        三个路由（提交 / 状态 / 签名下载）
  deps.py               身份与权限桩（S2-IAM、S6-SOPR-006 对接点）
  export/columns.py     四张表列白名单（中文列名唯一来源）
  export/queries.py     四张表的查询与行数统计（S3-SOP 数据对接点）
  export/xlsx_writer.py xlsx 渲染（数值单元格）
  export/csv_zip.py     csv 四文件打 zip
  export/storage.py     LocalStorage（HMAC 链接）+ S3Storage（SigV4 预签名）
  export/queue.py       Memory / Inline / Redis 三种队列
  export/limiter.py     并发席位（DB 权威 + Redis 快速路径）
  export/service.py     提交、执行、状态、下载
  export/worker.py      Redis worker 进程入口
  models.py             SOP 模板/实例/步骤 + 导出任务表
  seed.py               虚构数据工厂（样例与测试共用）
scripts/generate_sample.py  生成 samples/ 下的样例 xlsx / zip
samples/                样例文件（虚构数据）
tests/                  90 条 pytest 用例
alembic/                初始迁移
```

## 7. 与既有系统的对接点

### S3-SOP（SOP 模板与执行数据）

本服务通过 SQLAlchemy 读三张表：`sop_templates`、`sop_instances`、`sop_instance_steps`。
所有取数集中在 `app/export/queries.py`：生产对接时把这三张表换成 S3-SOP 的只读库视图
或实现同签名的查询函数即可，渲染与限额逻辑不动。字段需求见 `app/models.py` 与
`app/export/columns.py`。

### S6-SOPR-006（权限）

权限点 `sop_review:export`，或角色 `sop_admin / sop_reviewer / site_manager / org_admin`
任一满足即可导出；数据范围用 `X-Site-Scope`（会所 ID 逗号分隔）裁剪，为空表示总部不限。
规则实现在 `app/deps.py` 的 `CurrentUser.can_export()` 与 `require_export_permission()`，
替换为 S6-SOPR-006 的真实鉴权客户端时只改这一个文件。

### S2-IAM（身份）

本服务**不解析 JWT**，只信任网关（S2-IAM API Gateway 插件）校验后注入的请求头：
`X-User-Id`、`X-Org-Id`、`X-Roles`、`X-Permissions`、`X-Site-Scope`、`X-User-Name`。
私有化部署中这比每个服务各解析一次令牌更安全。若没有网关，在 `get_current_user`
里改为调用 S2-IAM 的 `/introspect` 即可，其它代码不变。

## 8. 数据库迁移

```bash
SOP_EXPORT_DATABASE_URL=postgresql+psycopg://<user>:<password>@<host>/<db> alembic upgrade head
```

本地默认 SQLite：应用启动会自动建表（仅开发/测试）。CI/验收使用 PostgreSQL 16（pgvector）：
先用 `alembic upgrade head` 建表，再跑同一套 pytest 用例；服务启动不会在 PostgreSQL 上建表。
实跑日志：`docs/evidence/alembic-postgresql16-head.txt`、`docs/evidence/pytest-postgresql16.txt`。
`docs/evidence/` 下所有日志都是在仓库根目录用相对路径重跑命令得到的原始输出（`scripts/generate_sample.py` 也只打印
`samples/…` 相对路径），因此日志里不含本机绝对路径、用户名或口令。

## 9. 测试

### 9.1 本地默认（SQLite）

```bash
pytest -q
```

### 9.2 CI / 验收（PostgreSQL 16 + pgvector）

```bash
export SOP_EXPORT_DATABASE_URL="postgresql+psycopg://<user>:<password>@<host>:<port>/<db>"
alembic upgrade head          # 目标库建表（head = 352b07f97e6f）
pytest -q                     # 同一套 90 条用例，断言无需改动
```

`tests/conftest.py` 优先读环境变量 `SOP_EXPORT_DATABASE_URL`：未设置时维持内存 SQLite
（每个用例一个全新库）；指向 PostgreSQL 时，每个用例开始前 `TRUNCATE` 四张业务表，
保持「每个用例一个干净库」的等价起点。SQLite 与 PostgreSQL 16 两种跑法都是 90 条全绿。

覆盖关系（每条 AC 至少一条可失败断言）：

| AC | 用例文件 |
| --- | --- |
| AC1 四表 xlsx + 中文列名 + 数值列可求和 + 样例不过期 | `tests/test_ac1_sample_xlsx.py`、`tests/test_writer_edge_cases.py` |
| 同一数据集两次导出字节一致 | `tests/test_byte_determinism.py` |
| AC1 csv 4 文件 zip | `tests/test_csv_zip.py` |
| AC2 提交 422 / 执行期兜底 | `tests/test_ac2_row_limit.py`、`tests/test_export_status_download.py` |
| AC3 并发第 3 个被拒、席位释放 | `tests/test_ac3_concurrency.py` |
| AC4 表头与值都不含敏感字段（xlsx + csv） | `tests/test_ac4_no_pii.py` |
| API 参数校验、状态机、下载签名 | `tests/test_export_api.py`、`tests/test_export_status_download.py` |
| 队列 / 存储 / 限额单元语义 | `tests/test_storage_queue_limiter.py` |
| 字节确定性（两次导出 sha256 相同） | `tests/test_byte_determinism.py` |
| 签名密钥必填（缺失/31 字符失败，显式生效） | `tests/test_config_secret.py` |
| 下载头注入：回退名白名单 + RFC 5987 编码 + 端到端响应头 | `tests/test_download_header.py` |

## 10. 已知边界

- CI 内不连真 Redis / 真 S3：Redis 行为用内存替身断言（LPUSH/BRPOP 语义、席位 TTL），
  S3 预签名只校验结构与参数，联调需在客户环境做一次真上传/下载；
- 单任务在单 worker 内串行执行，大导出（接近 5 万行）耗时取决于数据库与存储带宽；
- 行数上限按四张表总和计算，若只关心明细表可调整 `count_rows()`；
- 下载链接不续期，任务过期后需要重新提交导出（不复用旧文件）；
- `inline` 队列仅用于本地演示，生产必须用 `redis`。
