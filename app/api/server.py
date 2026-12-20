"""
FastAPI 接口层与项目闭环入口

负责承接前端的任务提交、任务取消、文件上传/下载、输出文件列表查询和
WebSocket 长连接。HTTP 接口只做轻量调度，真正的 DeepAgents 执行放到后台
任务中；执行进度、工具调用和最终结果由 monitor 按 thread_id 推送给前端。
"""

import asyncio
import shutil
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Annotated
from uuid import UUID, uuid4

import uvicorn
from fastapi import (
    FastAPI,
    File,
    Form,
    HTTPException,
    Request,
    UploadFile,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from pydantic import BaseModel, field_validator

from app.agent.agent_runtime import (
    AGENT_REGISTRY,
    DEFAULT_AGENT_ID,
    UnknownAgentError,
    resolve_agent_factory,
    run_deep_agent,
    validate_session_id,
)
from app.api.dependencies import (
    get_agent_registry,
    get_checkpointer,
    get_session_history,
)
from app.api.monitor import manager
from app.dao.repository.session_history import SessionHistoryRepository
from app.infrastructure.postgres.checkpointer import PostgresCheckpointerManager
from app.infrastructure.postgres.manager import PostgresManager
from app.infrastructure.postgres.settings import PostgresSettings
from app.infrastructure.redis.manager import RedisManager
from app.infrastructure.redis.settings import RedisSettings


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """
    服务生命周期入口。

    启动时绑定当前事件循环到 WebSocket 管理器，确保后台 Agent 任务可以把
    monitor 事件投递回 FastAPI 所在的 loop。
    """
    loop = asyncio.get_running_loop()
    manager.set_loop(loop)
    print(f"[Server] WebSocket Manager bound to loop: {id(loop)}")

    postgres = PostgresManager(PostgresSettings())
    redis = RedisManager(RedisSettings())
    checkpointer_manager = PostgresCheckpointerManager(postgres.settings)
    session_history = SessionHistoryRepository(postgres)

    try:
        await postgres.connect()
        await session_history.ensure_schema()
        await redis.connect()
        await checkpointer_manager.connect()
    except BaseException:
        await checkpointer_manager.close()
        await redis.close()
        await postgres.close()
        raise

    _app.state.postgres = postgres
    _app.state.redis = redis
    _app.state.checkpointer_manager = checkpointer_manager
    _app.state.checkpointer = checkpointer_manager.get_checkpointer()
    _app.state.agent_registry = AGENT_REGISTRY
    _app.state.session_history = session_history
    print(
        "[Server] PostgreSQL, checkpointer, and Redis connected: "
        f"{postgres.settings.host}:{postgres.settings.port}/"
        f"{postgres.settings.db} (checkpoint schema: "
        f"{postgres.settings.checkpointer_schema})"
    )

    try:
        yield
    finally:
        await checkpointer_manager.close()
        await redis.close()
        await postgres.close()


# 当前文件位于 app/api/server.py，运行时目录统一收敛到 app 目录
current_dir = Path(__file__).resolve().parent
project_root = current_dir.parent

app = FastAPI(title="DeepAgents API", lifespan=lifespan)

# 保存 thread_id -> 后台 Agent 任务，用于同一会话任务替换和主动取消
active_tasks: dict[str, asyncio.Task] = {}

# output 保存每个会话最终工作区，前端只允许从这里浏览和下载生成文件
output_dir = project_root / "output"
output_dir.mkdir(exist_ok=True)

# updated 暂存用户上传文件，run_deep_agent 启动时会复制到对应 output/session_xxx
updated_dir = project_root / "updated"
updated_dir.mkdir(exist_ok=True)

# 教学项目通常前后端分别本地启动，这里放开跨域以便 Vite 页面直接调用 API
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


class TaskRequest(BaseModel):
    """前端启动任务时提交的请求体。"""

    query: str
    thread_id: str | None = None
    agent_id: str = DEFAULT_AGENT_ID

    @field_validator("thread_id")
    @classmethod
    def validate_thread_id(cls, value: str | None) -> str | None:
        """Reject unsafe client IDs before they reach paths or checkpoint keys."""
        if value is None:
            return None
        return validate_session_id(value)


class SessionHistoryMessageResponse(BaseModel):
    """One public user or assistant message used to restore a session."""

    sequence: int
    message_id: UUID
    session_id: str
    agent_id: str
    run_id: UUID
    role: str
    content: str
    created_at: datetime


class SessionHistoryResponse(BaseModel):
    """Ordered public history for one session."""

    session_id: str
    messages: list[SessionHistoryMessageResponse]


def _forget_task(thread_id: str, task: asyncio.Task) -> None:
    """
    清理已结束任务的登记关系。

    done_callback 触发时，active_tasks 中可能已经被新任务替换；只有仍是同一个
    task 时才删除，避免误清理同 thread_id 下刚启动的新任务。
    """
    if active_tasks.get(thread_id) is task:
        active_tasks.pop(thread_id, None)


@app.post("/api/task")
async def run_task(payload: TaskRequest, request: Request):
    """
    启动一次 DeepAgents 后台任务。

    HTTP 请求只负责创建后台协程并立即返回，后续执行轨迹、子智能体调用和最终
    答案都会由 monitor 通过 `/ws/{thread_id}` 推送给同一会话的前端。
    """
    agent_registry = get_agent_registry(request)
    try:
        agent_factory = resolve_agent_factory(agent_registry, payload.agent_id)
    except UnknownAgentError as exc:
        raise HTTPException(status_code=400, detail="不支持的 Agent") from exc

    checkpointer = get_checkpointer(request)
    session_history = get_session_history(request)
    thread_id = payload.thread_id or str(uuid4())

    # 同一个 thread_id 只保留一个活跃任务，新任务会先取消旧任务，避免并发写同一会话目录
    old_task = active_tasks.get(thread_id)
    if old_task and not old_task.done():
        old_task.cancel()

    # create_task 把长耗时 Agent 执行交给事件循环，接口本身不用等待最终结果
    task = asyncio.create_task(
        run_deep_agent(
            payload.query,
            thread_id,
            payload.agent_id,
            agent_factory,
            checkpointer,
            session_history,
        )
    )
    active_tasks[thread_id] = task
    task.add_done_callback(lambda finished_task: _forget_task(thread_id, finished_task))

    return {"status": "started", "thread_id": thread_id}


@app.get(
    "/api/sessions/{session_id}/messages",
    response_model=SessionHistoryResponse,
)
async def list_session_messages(session_id: str, request: Request):
    """Return shared public history for a session in sequence order."""
    try:
        session_id = validate_session_id(session_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="无效的 thread_id") from exc

    session_history = get_session_history(request)
    records = await session_history.list_messages(session_id)
    return SessionHistoryResponse(
        session_id=session_id,
        messages=[
            SessionHistoryMessageResponse(
                sequence=record.sequence,
                message_id=record.message_id,
                session_id=record.session_id,
                agent_id=record.agent_id,
                run_id=record.run_id,
                role=record.role,
                content=record.content,
                created_at=record.created_at,
            )
            for record in records
        ],
    )


@app.post("/api/task/{thread_id}/cancel")
async def cancel_task(thread_id: str):
    """
    取消指定 thread_id 对应的后台 Agent 任务。

    注意：取消会向 asyncio.Task 注入 CancelledError。若底层第三方工具正在执行不可中断
    的同步阻塞调用，任务可能需要等该调用返回后才会真正结束。
    """
    try:
        thread_id = validate_session_id(thread_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="无效的 thread_id") from exc

    task = active_tasks.get(thread_id)
    if not task or task.done():
        active_tasks.pop(thread_id, None)
        raise HTTPException(status_code=404, detail="任务不存在或已结束")

    # 先发出取消信号，再短暂等待协程响应；若底层阻塞中，则返回 cancelling 给前端继续展示状态
    task.cancel()
    try:
        await asyncio.wait_for(task, timeout=1.0)
    except asyncio.CancelledError:
        _forget_task(thread_id, task)
        return {"status": "cancelled", "thread_id": thread_id}
    except TimeoutError:
        return {"status": "cancelling", "thread_id": thread_id}
    except Exception as e:  # noqa: BLE001 - background task failures map to cancel response
        _forget_task(thread_id, task)
        return {"status": "cancelled", "thread_id": thread_id, "message": str(e)}

    _forget_task(thread_id, task)
    return {"status": "cancelled", "thread_id": thread_id}


@app.post("/api/upload")
async def upload_files(
    files: Annotated[list[UploadFile], File(...)],
    thread_id: Annotated[str, Form(...)],
):
    """
    文件上传接口 (File Upload)。

    目标：
    1. 接收用户上传的一个或多个文件。
    2. 保存到 `updated/session_{thread_id}` 目录。
    3. 供 Agent 在后续任务中读取和分析。

    Args:
        files (List[UploadFile]): 文件对象列表。
        thread_id (str): 关联的任务会话 ID。
    """
    try:
        thread_id = validate_session_id(thread_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="无效的 thread_id") from exc

    # 上传文件先按会话隔离保存，避免不同任务读取到彼此的附件
    target_dir = updated_dir / f"session_{thread_id}"
    target_dir.mkdir(parents=True, exist_ok=True)

    saved_files = []
    for file in files:
        file_path = target_dir / file.filename
        # 直接复制文件流，避免大文件一次性读入内存
        with file_path.open("wb") as buffer:
            shutil.copyfileobj(file.file, buffer)
        saved_files.append(file.filename)

    return {"status": "uploaded", "files": saved_files}


@app.get("/api/download")
async def download_file(path: str):
    """
    文件下载接口 (File Download)。

    目标：
    1. 根据绝对路径下载文件。
    2. 严格的安全检查，防止越权访问。

    Args:
        path (str): 文件的绝对路径 (通常从 list_files 接口获取)。
    """
    try:
        # resolve 后再做 is_relative_to，防止 `../` 之类的路径穿越到 output 之外
        abs_path = Path(path).resolve()
        output_abs = output_dir.resolve()

        if not abs_path.is_relative_to(output_abs):
            return {"error": "拒绝访问: 只能下载输出目录下的文件"}
    except Exception:  # noqa: BLE001 - invalid path input maps to API error response
        return {"error": "无效的路径参数"}

    if not abs_path.exists():
        return {"error": "文件不存在"}

    # FileResponse 会以流式响应返回文件内容，并让浏览器使用原文件名下载
    return FileResponse(abs_path, filename=abs_path.name)


@app.get("/api/files")
async def list_files(path: str):
    """
    文件列表查询接口 (File Explorer)。

    目标：
    1. 列出指定目录下的所有生成文件。
    2. 提供文件元数据（大小、修改时间、下载所需路径）。
    3. 严格的安全检查，防止路径遍历攻击。

    Args:
        path (str): 目标目录的绝对路径 (必须在 output 目录下)。
    """
    print(f"[DEBUG] 请求文件列表: {path}")

    try:
        # 和下载接口保持同一条安全边界：前端只能查看 output 目录内部内容
        abs_path = Path(path).resolve()
        output_abs = output_dir.resolve()

        if not abs_path.is_relative_to(output_abs):
            print(f"[ERROR] 拒绝访问: {abs_path} 不在 {output_abs} 目录下")
            return {"error": "拒绝访问: 只能访问输出目录下的文件"}

    except Exception as e:  # noqa: BLE001 - path errors map to API error response
        print(f"[ERROR] 路径解析失败: {e}")
        return {"error": f"路径无效: {e}"}

    if not abs_path.exists():
        return {"error": "目录不存在"}

    files = []
    try:
        # 递归返回文件元数据，前端据此渲染文件列表并发起下载请求
        for file_path in abs_path.rglob("*"):
            if file_path.is_file():
                stat = file_path.stat()
                files.append(
                    {
                        "name": file_path.name,
                        "type": "file",
                        "path": str(file_path),
                        "size": stat.st_size,
                        "mtime": stat.st_mtime,
                    }
                )

    except Exception as e:  # noqa: BLE001 - filesystem traversal errors map to API response
        print(f"[ERROR] 遍历文件失败: {e}")
        return {"error": str(e)}

    # 最新生成的文件排在前面，方便用户优先看到本次任务产物
    files.sort(key=lambda x: x.get("mtime", 0), reverse=True)
    print(f"[DEBUG] 找到 {len(files)} 个文件")
    return {"files": files}


@app.websocket("/ws/{thread_id}")
async def websocket_endpoint(websocket: WebSocket, thread_id: str):
    """
    WebSocket 实时通讯核心接口 (Real-time Communication)。

    连接建立后，ConnectionManager 会用 thread_id 保存 WebSocket。monitor 后续
    发送事件时只需要按 thread_id 查找连接，就能把进度推给对应页面。循环中的
    receive_text 用于接收前端心跳，避免连接空闲断开。
    """
    print(f"会话向我们发起了请求，要求建立连接：{thread_id} 对应：{websocket}")

    # 连接建立后立即按 thread_id 注册，monitor 后续才能把事件定向推给当前页面
    await manager.connect(websocket, thread_id)

    try:
        while True:
            # 前端通常发送 ping 心跳；服务端回复 pong，顺便维持连接活跃
            data = await websocket.receive_text()
            await websocket.send_json(
                {"type": "pong", "message": f"服务端已收到: {data}"}
            )

    except WebSocketDisconnect:
        # 只移除当前 WebSocket 实例，避免旧连接断开时误删同 thread_id 的新连接
        manager.disconnect(websocket, thread_id)
        print(f"[WebSocket] 客户端已断开: {thread_id}")

    except Exception as e:  # noqa: BLE001 - websocket layer must report and disconnect
        print(f"[WebSocket] 连接异常: {e}")
        manager.disconnect(websocket, thread_id)


if __name__ == "__main__":
    uvicorn.run("api.server:app", host="0.0.0.0", port=8000, reload=True)
