import { describe, expect, it } from "vitest";
import { historyMessagesToTurns, mergeHistoricalTurns } from "./sessionHistory";
import type { SessionHistoryMessage } from "../types";

function message(
  sequence: number,
  role: "user" | "assistant",
  content: string,
  runId = "run-1",
  agentId = "research"
): SessionHistoryMessage {
  return {
    sequence,
    message_id: `message-${sequence}`,
    session_id: "session-1",
    agent_id: agentId,
    run_id: runId,
    role,
    content,
    created_at: "2026-12-20T10:00:00+08:00"
  };
}

describe("historyMessagesToTurns", () => {
  it("groups each user/assistant pair by run_id in sequence order", () => {
    const turns = historyMessagesToTurns([
      message(4, "assistant", "第二个回答", "run-2", "database"),
      message(1, "user", "第一个问题", "run-1"),
      message(3, "user", "第二个问题", "run-2", "database"),
      message(2, "assistant", "第一个回答", "run-1")
    ]);

    expect(turns).toHaveLength(2);
    expect(turns[0]).toMatchObject({
      id: "message-2",
      content: "第一个问题",
      result: "第一个回答",
      agentId: "research",
      historical: true,
      isRunning: false
    });
    expect(turns[1]).toMatchObject({
      content: "第二个问题",
      result: "第二个回答",
      agentId: "database"
    });
  });

  it("keeps local turns that are not part of the loaded history", () => {
    const historical = historyMessagesToTurns([
      message(1, "user", "历史问题", "run-1"),
      message(2, "assistant", "历史回答", "run-1")
    ]);
    const localTurn = {
      id: "local-run",
      content: "当前问题",
      events: [],
      files: [],
      isRunning: true,
      result: "",
      timestamp: "2026-12-20T10:01:00+08:00"
    };

    expect(mergeHistoricalTurns(historical, [localTurn])).toHaveLength(2);
    expect(mergeHistoricalTurns(historical, historical)).toHaveLength(1);
  });
});
