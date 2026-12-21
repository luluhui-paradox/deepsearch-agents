# DeepSearch Agents 工程文档

本目录区分“当前系统架构”和“工程实施过程”。

```text
docs/
├── architecture/                  # 当前系统架构，唯一有效
├── lifecycle/                     # 按需求保存实施过程
│   └── YYYYMMDD/<requirement>/
│       ├── task.md
│       ├── design.md
│       └── acceptance.md
├── reviews/                       # 尚未立项的审查与需求候选
├── images/                        # README 使用的静态图片
└── knowledge_base/                # RAGFlow 示例资料
```

## 当前系统架构

- [架构文档索引](./architecture/README.md)
- [系统总体架构](./architecture/overview.md)
- [Agent 运行时](./architecture/agent-runtime.md)
- [数据与持久化](./architecture/persistence.md)
- [接口与协议](./architecture/interfaces.md)

## 工程实施记录

- [需求总索引](./lifecycle/README.md)
- [需求模板](./lifecycle/_template/task.md)
- [设计模板](./lifecycle/_template/design.md)
- [验收模板](./lifecycle/_template/acceptance.md)

## 审查与需求候选

- [2026-12-21 智能体前后端交互接口审查](./reviews/20261221-agent-interaction-api-review.md)

## 文档维护规则

1. `architecture/` 只描述当前已经验收并实际生效的系统行为。
2. `lifecycle/` 按需求保存当时的需求、设计和验收记录，允许保留已被替代的方案。
3. 每个需求目录固定包含 `task.md`、`design.md`、`acceptance.md`。
4. 新需求使用 `lifecycle/YYYYMMDD/<requirement-slug>/` 命名，日期表示需求创建日期。
5. 代码实现和验收通过后，再同步更新 `architecture/`。
6. 设计被替代时，在 `design.md` 中记录 `superseded_by`，并更新 `lifecycle/README.md`。

任务生命周期：

```text
task.md -> design.md -> 代码实现与测试 -> acceptance.md -> architecture/
```

`docs/reviews/` 保存尚未形成正式需求前的审查结论；`docs/images/` 和
`docs/knowledge_base/` 是资料目录，不属于任务生命周期记录。
