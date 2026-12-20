export type ConnectionState = "connecting" | "connected" | "reconnecting" | "closed";

export type MonitorEventName =
  | "session_created"
  | "tool_start"
  | "tool_end"
  | "tool_error"
  | "assistant_call"
  | "assistant_complete"
  | "task_result"
  | "task_cancelled"
  | "error"
  | string;

export interface MonitorEventData {
  [key: string]: unknown;
  run_id?: string;
  parent_run_id?: string;
  parent_ids?: string[];
  tool_call_id?: string;
  agent?: string;
  tool_name?: string;
  assistant_name?: string;
  duration_ms?: number;
  output_preview?: string;
  error?: string;
}

export interface MonitorMessage {
  type: "monitor_event";
  event: MonitorEventName;
  message: string;
  data: MonitorEventData;
  timestamp: string;
}

export interface PongMessage {
  type: "pong";
  message: string;
}

export type SocketMessage = MonitorMessage | PongMessage;

export interface TaskResponse {
  status: "started" | string;
  thread_id: string;
}

export interface CancelTaskResponse {
  status: "cancelled" | "cancelling" | string;
  thread_id: string;
  message?: string;
}

export interface UploadResponse {
  status: "uploaded" | string;
  files: string[];
}

export interface SessionHistoryMessage {
  sequence: number;
  message_id: string;
  session_id: string;
  agent_id: string;
  run_id: string;
  role: "user" | "assistant" | string;
  content: string;
  created_at: string;
}

export interface SessionHistoryResponse {
  session_id: string;
  messages: SessionHistoryMessage[];
}

export interface OutputFile {
  name: string;
  type: "file" | string;
  path: string;
  size: number;
  mtime: number;
}

export interface FileListResponse {
  files?: OutputFile[];
  error?: string;
}

export interface UploadedItem {
  uid: string;
  name: string;
  size: number;
  raw: File;
}
