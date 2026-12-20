# DAO 与 Redis 连接层实施设计

| 字段 | 值 |
|---|---|
| task_id | `20261207-dao-redis-connection` |
| 设计状态 | approved |
| 对应任务 | [task.md](./task.md) |
| 验收记录 | [acceptance.md](./acceptance.md) |
| 当前架构 | [persistence.md](../../../architecture/persistence.md) |

## 1. 设计范围与边界

- 目标：完成 PostgreSQL/pgvector 和 Redis 的基础连接实现
- 实施范围：配置读取、连接创建、Session/客户端获取、健康检查、生命周期释放
- 不在本次范围：缓存策略、缓存键规范、TTL、缓存回源、Repository、业务表模型、Agent 工具重写

## 2. 背景

当前项目使用 FastAPI 和异步 Agent 执行链路，并已启动以下基础服务：

```text
PostgreSQL/pgvector
  host: localhost
  port: 5433
  database: deepsearch_db

Redis
  host: localhost
  port: 6380
```

项目已采用方案 B，将 PostgreSQL 和 Redis 连接基础设施统一放入 `app/infrastructure`。
项目依赖中已加入 `asyncpg`、`redis`、`pgvector` 和异步 SQLAlchemy。

本次只解决一个问题：应用如何可靠地创建、复用、检查和释放 PostgreSQL 与 Redis 连接。

## 3. 设计原则

1. 与现有 FastAPI 异步调用链保持一致，使用异步驱动和异步客户端。
2. 连接实例在应用启动阶段创建，在应用关闭阶段释放。
3. 请求和后台任务获取短生命周期 Session，不重复创建 Engine。
4. 配置在应用启动时校验，避免运行到第一次查询时才发现参数错误。
5. 连接层只负责连接和基础健康检查，不承载业务查询或缓存逻辑。
6. 连接对象不直接暴露给 LLM，不把密码或完整 DSN 写入日志。

## 4. 技术选型

| 组件 | 技术选择 | 原因 |
|---|---|---|
| PostgreSQL ORM | SQLAlchemy 2.x Async | 与异步应用一致，连接池和 Session 生态完整 |
| PostgreSQL 驱动 | `asyncpg` | SQLAlchemy 支持成熟，适合异步查询 |
| pgvector 类型 | `pgvector.sqlalchemy.Vector` | 后续声明向量列时使用 |
| Redis 客户端 | `redis.asyncio.Redis` | 官方异步客户端，支持连接池和自动健康检查 |
| 配置管理 | `pydantic-settings` | 统一读取 `.env`，支持类型校验 |

本项目的主业务查询使用异步 SQLAlchemy + `asyncpg`，避免把同步数据库访问作为默认路径。
如果某个数据库客户端只提供同步 API，可以在局部通过 `run_in_threadpool` 或
`anyio.to_thread.run_sync` 隔离，但不得在 `async def` 中直接执行阻塞式数据库调用。

线程池方案并不是完全不可用，只是会增加线程调度、连接池调优和取消传播成本。
本项目以数据库查询为主要链路，统一使用异步驱动更简单。

## 5. PostgreSQL schema 约定

本次连接层使用一个数据库和一个 Engine：

```text
deepsearch_db
├── business
├── vector_store
└── public
```

`business` 和 `vector_store` 是同一个数据库内的两个 schema，因此可以共用同一个
Session 和事务，也可以进行跨 schema JOIN。

这两个 schema 是当前阶段的初始 schema，后续允许增加新 schema。新增 schema 不需要改变
Engine、Session 工厂或 Redis 连接设计，只需要增加数据库初始化/迁移和对应模型。
业务代码应始终显式指定 schema，不依赖隐含的 `search_path`。

连接层不负责创建 schema。schema 由 `docker/postgres/01-init.sql` 或后续迁移负责。

pgvector 扩展同样由数据库初始化处理：

```sql
CREATE EXTENSION IF NOT EXISTS vector;
```

本次只要求应用能够连接 `deepsearch_db`，不创建具体业务表或向量表。

## 6. 目录设计

```text
app/
├── infrastructure/
│   ├── postgres/
│   │   ├── __init__.py
│   │   ├── settings.py       # PostgreSQL 环境变量和 DSN 生成
│   │   ├── manager.py        # AsyncEngine、Session 工厂、生命周期
│   │   ├── errors.py         # 连接异常
│   │   └── health.py         # PostgreSQL 连通性检查
│   └── redis/
│       ├── __init__.py
│       ├── settings.py       # Redis 环境变量
│       ├── manager.py        # 分 DB 客户端和生命周期
│       ├── errors.py         # 连接和 DB 范围异常
│       └── health.py         # Redis PING 检查
├── dao/
│   └── model/                # 后续业务表和向量表模型
└── api/
    └── dependencies.py       # 从 app.state 获取连接对象的 FastAPI 依赖
```

`app/dao/model` 继续保留为后续模型目录，本次不添加模型文件。

`app/infrastructure/redis` 本次只提供连接管理，不创建 `cache.py`。

## 7. 配置设计

### 7.1 PostgreSQL

```env
POSTGRES_HOST=localhost
POSTGRES_PORT=5433
POSTGRES_USER=deep_agent
POSTGRES_PASSWORD=deep_agent
POSTGRES_DB=deepsearch_db

POSTGRES_POOL_SIZE=5
POSTGRES_MAX_OVERFLOW=10
POSTGRES_POOL_TIMEOUT=30
POSTGRES_POOL_RECYCLE=1800
POSTGRES_CONNECT_TIMEOUT=5
POSTGRES_COMMAND_TIMEOUT=30
POSTGRES_STATEMENT_TIMEOUT_MS=30000
POSTGRES_ECHO=false
```

连接 URL 由代码根据上述字段生成：

```text
postgresql+asyncpg://<user>:<password>@<host>:<port>/<database>
```

校验规则：

- host、user、password、database 不能为空；
- port 必须在 1 到 65535 之间；
- pool_size 和 max_overflow 不能为负数；
- pool_timeout 和 pool_recycle 必须大于 0；
- 配置对象禁止在 `repr()` 中显示密码；
- 日志只能显示 host、port 和 database。

### 7.2 Redis

```env
REDIS_HOST=localhost
REDIS_PORT=6380
REDIS_PASSWORD=deepsearch_redis
REDIS_DEFAULT_DB=0

REDIS_CONNECT_TIMEOUT=3
REDIS_SOCKET_TIMEOUT=3
REDIS_POOL_MAX_CONNECTIONS_PER_DB=5
REDIS_HEALTH_CHECK_INTERVAL=30
```

Redis 默认提供 0 到 15 共 16 个逻辑 DB。本次连接层允许调用方在获取客户端时显式指定
DB，例如 `get_client(db=3)`；不传参数时使用 `REDIS_DEFAULT_DB`。

不要在共享连接池上执行 `SELECT` 切换 DB。连接归还连接池后可能被其他调用复用，
手工切换会产生状态污染。连接层改为每个 Redis DB 维护独立客户端和连接池。

校验规则：

- host 和 password 不能为空；
- port 必须在 1 到 65535 之间；
- DB 编号必须在固定的 0 到 15 之间；
- 未指定默认 DB 时使用 0；
- timeout 必须大于 0；
- 连接池最大连接数必须大于 0。

每个 DB 独立连接池意味着理论上限为：

```text
已使用 DB 数量 * REDIS_POOL_MAX_CONNECTIONS_PER_DB
```

如果 16 个 DB 全部使用且每个 DB 最多 5 个连接，总上限为 80。实际使用时应只初始化
需要的 DB，并根据 Redis 连接数和应用并发量调整每 DB 的连接上限。

## 8. PostgreSQL 连接实现设计

### 8.1 PostgresManager 管理器

`app/infrastructure/postgres/manager.py` 提供：

```python
class PostgresManager:
    async def connect(self) -> None: ...
    async def close(self) -> None: ...
    async def ping(self) -> bool: ...
    def session(self) -> AsyncSession: ...
```

职责：

- `connect()`：创建 Engine，并执行一次 `SELECT 1` 验证连接。
- `close()`：调用 `await engine.dispose()` 释放连接池。
- `ping()`：用于启动检查和健康接口。
- `session()`：返回新的 `AsyncSession`。

Engine 建议参数：

```python
create_async_engine(
    settings.dsn,
    pool_size=settings.pool_size,
    max_overflow=settings.max_overflow,
    pool_timeout=settings.pool_timeout,
    pool_recycle=settings.pool_recycle,
    pool_pre_ping=True,
    echo=settings.echo,
    connect_args={
        "timeout": settings.connect_timeout,
        "command_timeout": settings.command_timeout,
        "server_settings": {
            "application_name": "deepsearch-agents",
            "statement_timeout": str(settings.statement_timeout_ms),
            "idle_in_transaction_session_timeout": "30000",
        },
    },
)
```

Session 工厂建议参数：

```python
async_sessionmaker(
    bind=engine,
    class_=AsyncSession,
    expire_on_commit=False,
    autoflush=False,
)
```

### 8.2 Session 获取方式

FastAPI 接口使用依赖：

```python
async def get_db_session(request: Request) -> AsyncIterator[AsyncSession]:
    postgres: PostgresManager = request.app.state.postgres
    async with postgres.session() as session:
        try:
            yield session
        except BaseException:
            await session.rollback()
            raise
```

后台 Agent 任务不使用 `Request`，通过独立上下文管理器获取 Session：

```python
@asynccontextmanager
async def session_scope(
    postgres: PostgresManager,
) -> AsyncIterator[AsyncSession]:
    async with postgres.session() as session:
        try:
            yield session
        except BaseException:
            await session.rollback()
            raise
```

本次连接层不自动提交事务。后续 Repository/Service 根据用例显式调用 `commit()` 或
`rollback()`。

### 8.3 连接边界

- Engine 和 Session 工厂只在应用启动时创建一次。
- 每个请求或工具调用创建独立 Session。
- Session 不跨越 LLM 调用、网络请求或文件生成操作。
- Engine 不放入工具参数，也不返回给 Agent。
- 多进程部署时，每个 Uvicorn worker 拥有独立 Engine 和连接池。

### 8.4 过载保护

异步查询不会自动限制数据库连接数。十万个协程同时发起查询时，连接池仍然只允许
有限数量的协程真正获取数据库连接，其余协程在池队列中等待。

单进程最大数据库连接数为：

```text
pool_size + max_overflow
```

当前建议值为：

```text
5 + 10 = 15 个连接/进程
```

如果启动 4 个 Uvicorn worker，理论最大连接数为：

```text
4 * 15 = 60 个连接
```

配置连接池时必须满足：

```text
worker 数量 * 单进程最大连接数 + 运维预留连接
    <= PostgreSQL max_connections
```

连接层必须提供以下保护：

1. 禁止使用 `NullPool` 为每次查询新建连接。
2. `pool_timeout` 到期后抛出明确的连接池等待超时，不能无限等待。
3. 设置数据库 `statement_timeout`，防止单条慢查询长期占用连接。
4. 设置 `idle_in_transaction_session_timeout`，防止忘记提交或回滚的事务占用连接。
5. Session 使用后必须关闭，异常路径必须执行回滚。
6. Agent 工具不得跨 LLM 推理、网络搜索或文件生成持有数据库连接。
7. 高并发入口增加任务级并发上限或限流，避免无限增长的任务都堆积在连接池外。

异步数据库驱动解决的是“等待数据库时不占用线程”，不能替代连接池上限、查询超时、
限流和 PostgreSQL 连接容量规划。

后续如果应用实例明显增多，可以引入 PgBouncer。当前单机教学环境优先使用应用侧连接池。

## 9. Redis 连接实现设计

### 9.1 RedisManager 管理器

`app/infrastructure/redis/manager.py` 提供：

```python
class RedisManager:
    async def connect(self) -> None: ...
    async def close(self) -> None: ...
    async def ping(self, db: int | None = None) -> bool: ...
    async def get_client(self, db: int | None = None) -> Redis: ...
```

每个 DB 使用独立客户端和连接池：

```python
Redis(
    host=settings.host,
    port=settings.port,
    password=settings.password,
    db=selected_db,
    decode_responses=True,
    socket_connect_timeout=settings.connect_timeout,
    socket_timeout=settings.socket_timeout,
    health_check_interval=settings.health_check_interval,
    max_connections=settings.pool_max_connections_per_db,
)
```

职责边界：

- `connect()`：创建默认 DB 客户端并执行 `PING`。
- `close()`：关闭所有已经创建的分 DB 客户端和连接池。
- `ping(db=None)`：检查指定 DB，未指定时检查默认 DB。
- `get_client(db=None)`：校验 DB 编号，返回对应客户端；客户端按需懒加载并缓存。

获取客户端示例：

```python
default_client = await redis_client.get_client()
db3_client = await redis_client.get_client(db=3)
db7_client = await redis_client.get_client(db=7)
```

每个 DB 第一次获取时创建独立客户端，并执行一次 `PING` 验证连接。后续获取直接复用
同一个客户端和连接池。多个并发请求首次获取同一个 DB 时，应使用 `asyncio.Lock`
避免重复创建客户端。

本次不提供 `get()`、`set()`、`delete()` 等缓存包装，也不定义缓存键。

### 9.2 Redis 不可用时的行为

本次采用**启动时快速失败**：

- `.env` 配置错误：直接阻止应用启动。
- 网络或鉴权失败：启动日志记录连接失败，并终止启动。

这样可以尽早发现容器未启动、端口错误或密码不一致。

启动阶段只验证默认 DB。其他 DB 在第一次通过 `get_client(db=...)` 获取时验证；
验证失败时抛出带有 DB 编号的 `RedisConnectionError`。

## 10. FastAPI 生命周期接入

现有 `app/api/server.py` 的 `lifespan` 扩展如下：

```python
@asynccontextmanager
async def lifespan(app: FastAPI):
    loop = asyncio.get_running_loop()
    manager.set_loop(loop)

    postgres = PostgresManager(postgres_settings)
    redis = RedisManager(redis_settings)

    await postgres.connect()
    await redis.connect()

    app.state.postgres = postgres
    app.state.redis = redis

    try:
        yield
    finally:
        await redis.close()
        await postgres.close()
```

启动和关闭顺序：

```text
初始化日志
  -> 连接 PostgreSQL
  -> 连接 Redis
  -> 写入 app.state
  -> 应用运行
  -> 关闭 Redis
  -> 释放 PostgreSQL
```

如果 PostgreSQL 连接失败，Redis 不继续初始化。

如果 Redis 连接失败，关闭已创建的 PostgreSQL Engine 后再抛出异常。

## 11. 应用内获取方式

HTTP 请求：

```python
db: AsyncSession = Depends(get_db_session)
```

后台任务和工具：

```python
postgres: PostgresManager = deps.postgres
async with session_scope(postgres) as session:
    ...
```

后续如果 Redis 连接需要传给工具，通过显式依赖容器传递：

```python
@dataclass
class RuntimeDependencies:
    postgres: PostgresManager
    redis: RedisManager
```

不在业务模块导入时直接实例化连接对象。

## 12. 异常与日志

建议只定义连接层异常：

```text
PostgresConnectionError
RedisConfigError
RedisConnectionError
```

处理规则：

- Pydantic 配置校验失败时启动阶段直接失败。
- 连接或鉴权失败抛连接层异常，保留底层异常作为 cause。
- 日志不输出密码、完整 DSN 或 Redis AUTH 命令。
- 健康检查只返回组件状态，不返回异常堆栈。
- 连接层不返回中文用户提示；具体提示由 API 层或 Agent 错误事件决定。

## 13. 健康检查

本次建议提供两个只读检查函数：

```python
async def check_postgres(postgres: PostgresManager) -> bool:
    return await postgres.ping()


async def check_redis(
    redis: RedisManager,
    db: int | None = None,
) -> bool:
    return await redis.ping(db=db)
```

可以用于后续 `/health/ready`：

```json
{
  "status": "ok",
  "postgres": "ok",
  "redis": "ok"
}
```

本次不新增业务接口，只保留健康检查能力供 lifespan 和测试使用。

## 14. 依赖调整

实现阶段新增：

```toml
"asyncpg>=0.30.0",
"pgvector>=0.4.0",
"redis>=5.2.0",
"sqlalchemy[asyncio]>=2.0.49",
```

`pydantic-settings` 当前已经作为间接依赖存在，建议提升为直接依赖，避免依赖传递关系变化。

本次不增加 Alembic。连接实现完成并通过验证后，立即从 `pyproject.toml` 和 `uv.lock`
中删除 `mysql-connector-python`。

## 15. 测试方案

### 15.1 单元测试

- PostgreSQL 环境变量缺失和非法端口。
- PostgreSQL DSN 正确生成，日志和 `repr()` 不泄露密码。
- Redis 环境变量缺失和非法 DB 编号。
- `get_client(db=0..15)` 的 DB 校验、默认 DB 回退和客户端复用。
- 应用依赖能够从 `app.state` 取得连接对象。

### 15.2 集成测试

- PostgreSQL `SELECT 1` 成功。
- 连接失败时抛出 `PostgresConnectionError`。
- `business` 和 `vector_store` schema 可访问。
- 请求结束后 Session 正确关闭。
- Redis `PING` 成功。
- 不同 DB 的客户端相互隔离，并在应用关闭时全部释放。
- Redis 密码错误时抛出 `RedisConnectionError`。
- FastAPI lifespan 正常启动，并在关闭时释放 Redis 和 PostgreSQL。

集成测试复用当前 Docker Compose；外部服务未启动时明确跳过，不伪造通过结果。

## 16. 实施顺序

1. 增加连接依赖并更新锁文件。
2. 实现 PostgreSQL 配置、PostgresManager 管理器和健康检查。
3. 实现 Redis 配置、RedisManager 管理器和健康检查。
4. 接入 FastAPI lifespan 与 `app.state`。
5. 增加 Session 和 Redis 客户端依赖获取函数。
6. 补充单元测试和集成测试。

## 17. 已确认决策

1. PostgreSQL 使用异步 SQLAlchemy + `asyncpg`。
2. Postgres schema 初始为 `business` 和 `vector_store`，后续允许继续增加。
3. PostgreSQL 或 Redis 连接失败时快速失败，终止应用启动。
4. Redis DB 范围固定为 0–15。
5. 每个 Redis DB 的连接池上限固定为 5。
6. Redis 客户端可以按 DB 懒加载，但只能创建 0–15 范围内的 DB 客户端。
7. 连接实现完成后立即删除 `mysql-connector-python`。
8. 目录和类命名采用方案 B：`app/infrastructure/postgres`、
   `app/infrastructure/redis`、`PostgresManager`、`RedisManager`。

## 18. 命名方案评审

当前占位目录为 `app/dao` 和 `app/redis_dao`。两者职责相同，都是外部基础设施连接，
但命名层级不对称：`dao` 偏向数据访问，`redis_dao` 又绑定具体技术。

### 方案 A：保持当前目录

```text
app/dao/conn/
├── settings.py
├── database.py
└── health.py

app/redis_dao/
├── settings.py
├── client.py
└── health.py
```

优点：

- 与当前已创建目录一致，不需要移动文件。
- 改动范围最小。

缺点：

- `dao` 和 `redis_dao` 的命名粒度不一致。
- Redis 连接管理器不是 DAO，放在 `redis_dao` 中语义不够准确。
- 后续模型和 Repository 也会放进 `app/dao`，连接基础设施和领域数据访问容易混在一起。

### 方案 B（已采用）：统一为 infrastructure

```text
app/infrastructure/
├── postgres/
│   ├── __init__.py
│   ├── settings.py       # PostgreSQL 配置
│   ├── manager.py        # Engine、Session 工厂、生命周期
│   └── health.py         # PostgreSQL 健康检查
└── redis/
    ├── __init__.py
    ├── settings.py       # Redis 配置
    ├── manager.py        # 分 DB 客户端管理和生命周期
    └── health.py         # Redis 健康检查

app/dao/
├── model/
└── repository/
```

推荐类名：

```text
PostgresManager
RedisManager
```

推荐理由：

- `infrastructure` 明确表达这是外部系统连接，而非业务 DAO。
- PostgreSQL 和 Redis 使用相同目录层级，结构对称。
- `app/dao` 只保留模型和 Repository，职责更清晰。
- `PostgresManager` 和 `RedisManager` 明确表示它们管理连接池和生命周期，
  不会被误认为一次请求的 Session 或底层 Redis 客户端。

### 方案 C：保持 DAO 顶层，只统一 Redis 命名

```text
app/dao/
├── conn/
├── model/
└── repository/

app/cache/
├── settings.py
├── manager.py
└── health.py
```

类名：

```text
DatabaseManager
RedisManager
```

优点：

- 比当前结构更对称。
- `cache` 比 `redis_dao` 更清楚地表达 Redis 的用途。

缺点：

- Redis 后续可能不只承担缓存，`cache` 名称可能再次变化。
- 仍会将 PostgreSQL 连接和业务 DAO 放在同一个顶层目录中。

### 命名建议结论

项目已采用方案 B：

```text
app/infrastructure/postgres/
app/infrastructure/redis/
app/dao/model/
app/dao/repository/
```

如果后续需要回退为较少目录迁移的方案，至少应保留：

```text
RedisClient
```

改名为：

```text
RedisManager
```

因为 `RedisClient` 实际承担的是多 DB 客户端、连接池和生命周期管理，而不是单个底层
`redis.asyncio.Redis` 实例。
