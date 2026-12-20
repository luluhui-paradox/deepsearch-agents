# 仓库开发指南

## 项目结构与模块组织

- `app/agent/` 包含主 DeepAgent、模型初始化、提示词配置，以及网络搜索、MySQL 和 RAGFlow 子智能体。
- `app/api/` 包含 FastAPI 服务、WebSocket 管理器和按请求隔离的会话上下文。`app/tools/` 存放 Agent 工具，可复用的辅助函数统一放在 `app/utils/`。
- `app/prompt/prompts.yml` 是 Agent 提示词的唯一数据源。`app/output/` 和 `app/updated/` 下的运行时文件已被忽略，不应提交。
- `frontend/src/` 包含 React/Vite 前端应用。API 与会话逻辑放在 `lib/` 和 `hooks/`，可复用的 UI 组件放在 `components/`。
- `examples/` 包含学习示例，`docs/` 包含知识库和架构文档，`docker/` 定义本地 MySQL 环境。后续自动化测试统一放在 `tests/`。

## 构建、测试与开发命令

```bash
uv sync
cp .env.example .env                  # 在本地填写真实的 API 密钥
docker compose -f docker/docker-compose.yaml up -d
uv run uvicorn app.api.server:app --host 0.0.0.0 --port 8000 --reload
pnpm --dir frontend install
pnpm --dir frontend dev
pnpm --dir frontend build             # 执行前端类型检查并构建
```

后端示例使用 `uv run python examples/<name>.py` 运行。安装 `pre-commit` 和 Ruff 后，提交前执行 `pre-commit run --all-files` 运行已配置的 Ruff 检查。

## 编码风格与命名约定

Python 使用 3.12，采用四空格缩进；函数和模块使用 `snake_case`，类使用 `PascalCase`，常量使用 `UPPER_SNAKE_CASE`。优先补充类型注解，并使用 `from app...` 形式的绝对导入。提示词变更统一放在 `prompts.yml`。

代码注释和必要的文档字符串使用中文。在代码意图不够直观时添加注释，重点说明非显然逻辑的设计意图、业务规则、不变量、安全或并发约束、框架行为差异以及必要的兼容处理。注释应简洁，并随代码变更同步更新或删除。不要添加只是重复描述表面逻辑的注释。

前端代码使用严格模式 TypeScript、两空格缩进、双引号、分号、`camelCase` 函数和变量，以及 `PascalCase` React 组件。编码风格应与相邻文件保持一致；项目未单独配置 JavaScript 格式化工具。

## 测试规范

使用 `uv run pytest` 运行后端测试。回归测试统一放在 `tests/` 下，文件命名为 `test_*.py`。当前未配置覆盖率阈值。未实际执行测试时不要声称测试通过，并明确记录测试依赖的外部服务。UI 变更通过 `pnpm --dir frontend build` 验证；依赖真实模型、数据库或知识库服务的流程，使用针对性示例进行验证。

## 提交与 Pull Request 规范

提交信息使用 Conventional Commit 风格，例如 `feat: add report export`、`fix: handle missing upload`、`docs: update setup` 或 `chore: refresh dependencies`。

Pull Request 应说明改动内容、后端/前端/配置影响、已执行的验证步骤，并关联相关 issue；涉及界面变化时附上 UI 截图。需要额外服务或 API 密钥时请明确注明。

## 安全与配置

禁止提交 `.env`、API 密钥、上传文件和生成的报告。新增配置占位项应同步添加到 `.env.example`；前端可通过 `frontend/.env.local` 配置 `VITE_API_BASE_URL` 和 `VITE_WS_BASE_URL`。



