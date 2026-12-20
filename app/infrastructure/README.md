# Infrastructure 连接层

本目录负责应用与外部基础设施之间的连接和生命周期管理，目前包含：

- PostgreSQL/pgvector
- LangGraph PostgreSQL checkpointer
- Redis

连接层只解决“如何可靠地创建、复用、检查和释放连接”，不包含业务 Repository、
缓存策略、Agent 工具或业务表模型。

当前架构见 [docs/architecture/persistence.md](../../docs/architecture/persistence.md)。
历史实施设计见
[docs/lifecycle/20261207/dao-redis-connection/design.md](../../docs/lifecycle/20261207/dao-redis-connection/design.md)。

## 目录结构

```text
app/infrastructure/
├── __init__.py
├── README.md
├── postgres/
│   ├── __init__.py
│   ├── checkpointer.py # LangGraph psycopg 连接池与 saver 生命周期
│   ├── errors.py       # PostgreSQL 连接异常
│   ├── health.py       # PostgreSQL 健康检查
│   ├── manager.py      # Engine、Session 工厂和生命周期
│   └── settings.py     # PostgreSQL 环境变量和 DSN
└── redis/
    ├── __init__.py
    ├── errors.py       # Redis 配置和连接异常
    ├── health.py       # Redis 健康检查
    ├── manager.py      # 分 DB 客户端和连接池管理
    └── settings.py     # Redis 环境变量
```

业务模型和 Repository 后续放在 `app/dao`，不要放进本目录。

## 整体架构

```text
FastAPI lifespan
  -> PostgresManager.connect()
  -> PostgresCheckpointerManager.connect()
  -> RedisManager.connect()
  -> app.state.postgres
  -> app.state.checkpointer
  -> app.state.agent_registry
  -> app.state.redis
  -> FastAPI dependencies / Agent runtime
  -> 短生命周期 Session / Redis DB client
```

连接管理器在整个应用进程中只创建一次。请求、后台任务和 Agent 工具复用管理器，
但不能复用一个请求级 `AsyncSession`。

## 应用生命周期

连接由 [app/api/server.py](../api/server.py) 的 FastAPI `lifespan` 管理。

启动顺序：

1. 创建 `PostgresManager`。
2. 创建 `RedisManager`。
3. 创建 `PostgresCheckpointerManager`。
4. PostgreSQL 执行 `SELECT 1`，Redis 默认 DB 执行 `PING`。
5. Checkpointer 校验 `checkpoint` schema 并执行 `AsyncPostgresSaver.setup()`。
6. 将管理器、共享 checkpointer 和 Agent 工厂注册表写入 `app.state`。
7. 应用开始接收请求。

关闭顺序：

1. 关闭 Checkpointer 的 `psycopg_pool.AsyncConnectionPool`。
2. 关闭所有已创建的 Redis 客户端和连接池。
3. 释放 PostgreSQL Engine。

任一连接失败都会阻止应用启动。

## PostgreSQL

### Manager

[postgres/manager.py](postgres/manager.py) 提供 `PostgresManager`：

```python
class PostgresManager:
    async def connect(self) -> None: ...
    async def close(self) -> None: ...
    async def ping(self) -> bool: ...
    def session(self) -> AsyncSession: ...
```

`PostgresManager` 负责：

- 创建应用级 `AsyncEngine`
- 创建 `async_sessionmaker`
- 启动时验证连接
- 关闭时释放连接池
- 提供请求级 `AsyncSession`

不要在每个接口或工具中重新创建 `PostgresManager`。

### Engine 配置

当前连接池配置：

```text
pool_size          = 5
max_overflow       = 10
单进程最大连接数   = 15
pool_timeout       = 30 秒
pool_recycle       = 1800 秒
statement_timeout  = 30000 毫秒
```

多进程部署时，每个 Uvicorn worker 都有独立连接池。总连接数必须小于 PostgreSQL
的 `max_connections`，并为运维连接预留空间。

### Session 使用

后台任务或非 FastAPI 请求使用：

```python
from app.infrastructure.postgres.manager import session_scope

async with session_scope(postgres) as session:
    result = await session.execute(query)
```

`session_scope()` 会：

- 创建独立 `AsyncSession`
- 正常结束后自动关闭 Session
- 出现异常时执行 `rollback`
- 将连接归还连接池

连接层不会自动 `commit`。写操作需要由 Repository 或 Service 明确提交。

FastAPI 接口可以使用依赖：

```python
from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import get_db_session


async def endpoint(session: AsyncSession = Depends(get_db_session)):
    ...
```

不要在 LLM 调用、网络搜索或文件生成期间一直持有 Session。

### PostgreSQL 环境变量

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

配置由 [postgres/settings.py](postgres/settings.py) 使用 `pydantic-settings` 校验。
`.env` 从当前工作目录加载，命令应在项目根目录执行。

密码使用 `SecretStr` 保存，配置对象的 `repr()` 不会直接显示明文密码。

### Schema

当前数据库为一个 PostgreSQL 数据库、三个业务/运行 schema：

```text
deepsearch_db
├── business
├── vector_store
├── checkpoint       # LangGraph checkpoint 表
└── public
```

初始化 SQL 位于 [docker/postgres/01-init.sql](../../docker/postgres/01-init.sql)。

初始化脚本只会在 PostgreSQL 数据目录首次创建时执行。已有数据卷需要手动创建新
schema 或通过后续迁移工具处理。

### LangGraph Checkpointer

[postgres/checkpointer.py](postgres/checkpointer.py) 提供
`PostgresCheckpointerManager`，负责：

- 创建独立的 `psycopg_pool.AsyncConnectionPool`
- 每条连接执行 `SET search_path TO checkpoint, public`
- 校验 `checkpoint` schema 已存在
- 创建 `AsyncPostgresSaver` 并执行 `setup()`
- 应用关闭时释放连接池

Checkpointer 与业务连接管理器共用连接信息，但不共用 SQLAlchemy Engine。
`checkpoint` schema 由 [01-init.sql](../../docker/postgres/01-init.sql) 初始化；
已有数据卷需先手工执行：

```sql
CREATE SCHEMA IF NOT EXISTS checkpoint AUTHORIZATION <应用数据库角色>;
GRANT USAGE, CREATE ON SCHEMA checkpoint TO <应用数据库角色>;
```

Checkpointer 配置：

```env
POSTGRES_CHECKPOINTER_SCHEMA=checkpoint
POSTGRES_CHECKPOINTER_POOL_MIN_SIZE=1
POSTGRES_CHECKPOINTER_POOL_MAX_SIZE=5
POSTGRES_CHECKPOINTER_CONNECT_TIMEOUT=10
```

## Redis

### Manager

[redis/manager.py](redis/manager.py) 提供 `RedisManager`：

```python
class RedisManager:
    async def connect(self) -> None: ...
    async def close(self) -> None: ...
    async def ping(self, db: int | None = None) -> bool: ...
    async def get_client(self, db: int | None = None) -> Redis: ...
```

应用启动时只验证默认 DB。其他 DB 在第一次获取客户端时创建并验证：

```python
default_client = await redis.get_client()
db3_client = await redis.get_client(db=3)
db15_client = await redis.get_client(db=15)
```

不传 `db` 时使用 `REDIS_DEFAULT_DB`。

### DB 隔离

Redis 支持 `0` 到 `15` 共 16 个逻辑 DB。

每个 DB 使用独立客户端和连接池，不通过共享连接执行 `SELECT` 切换 DB，避免连接归还
后污染其他调用。

每个 DB 默认最大 5 个连接。如果 16 个 DB 都实际使用，总连接上限为：

```text
16 * 5 = 80
```

客户端按需创建，不会在启动时初始化所有 16 个连接池。

### Redis 环境变量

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

注意：

- 当前 `RedisManager` 只提供连接管理。
- 尚未实现缓存键、TTL、Cache-aside、缓存失效等业务策略。
- Redis Cluster 只支持 DB 0；如果未来切换到 Cluster，需要使用 key 前缀隔离业务。

## FastAPI 依赖

[app/api/dependencies.py](../api/dependencies.py) 提供：

```python
get_postgres_manager(request) -> PostgresManager
get_redis_manager(request) -> RedisManager
get_db_session(request) -> AsyncIterator[AsyncSession]
```

使用示例：

```python
from fastapi import Depends, Request
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import get_db_session
from app.infrastructure.redis.manager import RedisManager
from app.api.dependencies import get_redis_manager


async def example(
    session: AsyncSession = Depends(get_db_session),
    redis: RedisManager = Depends(get_redis_manager),
):
    value = (await session.execute(text("SELECT 1"))).scalar_one()
    cache_client = await redis.get_client(db=3)
    return {"postgres": value, "redis_db": 3}
```

后台 Agent 任务无法使用 FastAPI `Request`。后续接入 Agent 工具时，应由任务入口
显式传递 `PostgresManager` 和 `RedisManager`，不能由工具自行创建新的连接管理器。

## 异常类型

PostgreSQL：

```text
PostgresConnectionError
```

Redis：

```text
RedisConfigError
RedisConnectionError
```

配置校验错误由 Pydantic 抛出。异常消息不包含数据库密码或 Redis 密码。

## 健康检查

```python
from app.infrastructure.postgres.health import check_postgres
from app.infrastructure.redis.health import check_redis

postgres_ok = await check_postgres(postgres)
redis_ok = await check_redis(redis, db=0)
```

健康检查执行轻量查询：

- PostgreSQL：`SELECT 1`
- Redis：`PING`

## 测试

仅运行连接层单元测试：

```bash
.venv/bin/pytest tests/test_infrastructure_connections.py -q
```

单元测试未设置集成开关时，真实服务测试会跳过。

运行真实 PostgreSQL 和 Redis 测试：

```bash
RUN_INTEGRATION_TESTS=1 .venv/bin/pytest \
  tests/test_infrastructure_connections.py -q
```

只运行 PostgreSQL `SELECT 1`：

```bash
RUN_INTEGRATION_TESTS=1 .venv/bin/pytest \
  tests/test_infrastructure_connections.py::test_live_postgres_select_1 -q
```

执行前确认服务正常：

```bash
docker compose -f docker/docker-compose.yaml ps
```

## 使用约束

1. 不在模块导入阶段建立真实连接。
2. 不在每个请求中创建 Engine 或 RedisManager。
3. 不把请求级 Session 放进 `app.state`。
4. 不让 Session 跨越 LLM、网络和文件处理操作。
5. 不直接修改共享 Redis 连接池的 DB。
6. 不在日志中输出密码、完整 DSN 或 AUTH 命令。
7. 不把数据库连接对象或 SQLAlchemy 实体直接返回给 Agent。

## 相关文件

- [PostgreSQL 配置](postgres/settings.py)
- [PostgreSQL 管理器](postgres/manager.py)
- [Redis 配置](redis/settings.py)
- [Redis 管理器](redis/manager.py)
- [FastAPI 依赖](../api/dependencies.py)
- [FastAPI 生命周期](../api/server.py)
- [数据库初始化 SQL](../../docker/postgres/01-init.sql)
- [连接层集成测试](../../tests/test_infrastructure_connections.py)
