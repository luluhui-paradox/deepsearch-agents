import type { ChatTurn } from "../components/ConversationThread";
import type { SessionHistoryMessage } from "../types";

interface HistoryGroup {
  user?: SessionHistoryMessage;
  assistant?: SessionHistoryMessage;
}

export function historyMessagesToTurns(messages: SessionHistoryMessage[]): ChatTurn[] {
  const sortedMessages = [...messages].sort((left, right) => left.sequence - right.sequence);
  const groups = new Map<string, HistoryGroup>();

  for (const message of sortedMessages) {
    const groupKey = message.run_id || message.message_id;
    const group = groups.get(groupKey) || {};
    if (message.role === "user") {
      group.user = message;
    } else if (message.role === "assistant") {
      group.assistant = message;
    }
    groups.set(groupKey, group);
  }

  return Array.from(groups.values()).flatMap((group) => {
    const primary = group.user || group.assistant;
    if (!primary) {
      return [];
    }

    const turnId = group.assistant?.message_id || group.user?.message_id || primary.message_id;
    return [
      {
        id: turnId,
        content: group.user?.content || "",
        events: [],
        files: [],
        isRunning: false,
        result: group.assistant?.content || "",
        timestamp: primary.created_at,
        agentId: group.assistant?.agent_id || group.user?.agent_id,
        historical: true
      }
    ];
  });
}

export function mergeHistoricalTurns(historicalTurns: ChatTurn[], existingTurns: ChatTurn[]): ChatTurn[] {
  const historicalIds = new Set(historicalTurns.map((turn) => turn.id));
  return [
    ...historicalTurns,
    ...existingTurns.filter((turn) => !historicalIds.has(turn.id))
  ];
}
