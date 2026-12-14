-- 启用 pgvector 扩展，供后续向量字段和相似度检索使用。
CREATE EXTENSION IF NOT EXISTS vector;

-- 业务表和向量表位于同一个数据库的不同 schema 中，便于跨 schema 关联查询。
CREATE SCHEMA IF NOT EXISTS business;
CREATE SCHEMA IF NOT EXISTS vector_store;

-- LangGraph checkpoint 使用独立 schema，避免与业务表混用。
CREATE SCHEMA IF NOT EXISTS checkpoint;
