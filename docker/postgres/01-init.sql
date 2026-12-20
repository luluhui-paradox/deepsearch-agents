-- 启用 pgvector 扩展，供后续向量字段和相似度检索使用。
CREATE EXTENSION IF NOT EXISTS vector;

-- 业务表和向量表位于同一个数据库的不同 schema 中，便于跨 schema 关联查询。
CREATE SCHEMA IF NOT EXISTS business;
CREATE SCHEMA IF NOT EXISTS vector_store;

-- 公共会话历史只保存用户问题和最终回答，不保存 Agent 内部工具消息。
CREATE TABLE IF NOT EXISTS business.session_messages (
    sequence BIGSERIAL PRIMARY KEY,
    message_id UUID NOT NULL UNIQUE,
    session_id TEXT NOT NULL,
    agent_id TEXT NOT NULL,
    run_id UUID NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
    content TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS session_messages_session_seq_idx
    ON business.session_messages (session_id, sequence);

-- 每个 Agent 在会话内维护自己的公共历史读取游标。
CREATE TABLE IF NOT EXISTS business.session_agent_cursors (
    session_id TEXT NOT NULL,
    agent_id TEXT NOT NULL,
    last_consumed_sequence BIGINT NOT NULL DEFAULT 0,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (session_id, agent_id)
);

-- LangGraph checkpoint 使用独立 schema，避免与业务表混用。
CREATE SCHEMA IF NOT EXISTS checkpoint;
