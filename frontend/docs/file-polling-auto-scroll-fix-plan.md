# 文件轮询导致聊天窗口自动滚底修复方案

## 1. 问题摘要

任务开始后，前端会持续请求 `/api/files` 获取本次会话的输出文件。每次轮询完成后，聊天窗口都会重新滚动到底部，导致用户无法停留在上面的历史内容。

当前现象不是 `/api/files` 接口异常，而是文件轮询触发了整条 React 状态更新链，最终重复执行了聊天容器自动滚动。

## 2. 根因分析

当前状态链如下：

```text
定时请求 /api/files
  -> setFiles(新数组)
  -> App 创建新的 turns 数组
  -> turns 发生变化
  -> 聊天容器执行 scrollTo(bottom)
```

具体位置：

1. `src/hooks/useDeepAgentSession.ts` 的 `refreshFiles()` 每次都执行：

   ```typescript
   setFiles(response.files || []);
   ```

   即使文件列表内容完全相同，JSON 响应也会生成全新的数组引用，React 会认为 `files` 已变化。

2. `src/App.tsx` 监听 `session.files`，并重新生成 `turns`：

   ```typescript
   return [...previous.slice(0, -1), nextLatestTurn];
   ```

   这里即使只是文件元数据刷新，也会创建新的 `turns` 数组。

3. `src/App.tsx` 的自动滚动 effect 依赖整个 `turns`：

   ```typescript
   useEffect(() => {
     streamNode.scrollTo({
       top: streamNode.scrollHeight,
       behavior: "smooth"
     });
   }, [turns]);
   ```

   因此每次文件轮询都会强制聊天窗口回到底部。

4. 文件轮询在任务结束后仍以 6 秒间隔继续运行，所以用户空闲阅读时也会反复触发。

`ConversationThread` 内部的思考时间线也会自动滚动，但它只修改自己的 `thinking-timeline` 容器，不是当前聊天窗口回到底部的主要原因。

## 3. 修复目标

- 文件列表没有变化时，不触发任何 UI 状态更新。
- 聊天窗口仅在出现新的对话内容且用户位于底部附近时自动滚动。
- 用户向上阅读历史内容时，不被后台事件或文件轮询打断。
- 任务结束后停止高频轮询，仅在结束阶段刷新一次文件。
- 保持现有接口和 WebSocket 协议不变。

不包含：重做聊天窗口布局、引入虚拟列表、修改后端文件接口。

## 4. 推荐修复方案

### 4.1 稳定文件列表引用

在 `useDeepAgentSession.ts` 中增加文件列表比较逻辑。使用 `path`、`size`、`mtime` 和顺序判断是否变化：

```typescript
function areOutputFilesEqual(
  previous: OutputFile[],
  next: OutputFile[]
): boolean {
  if (previous.length !== next.length) {
    return false;
  }

  return previous.every((file, index) => {
    const candidate = next[index];
    return (
      file.path === candidate.path &&
      file.size === candidate.size &&
      file.mtime === candidate.mtime
    );
  });
}
```

更新状态时保留旧引用：

```typescript
setFiles((previous) => {
  const next = response.files || [];
  return areOutputFilesEqual(previous, next) ? previous : next;
});
```

这样没有新文件时，`session.files` 不会变化，也不会继续创建新的 `turns`。

建议将比较函数放到 `src/lib/outputFiles.ts`，便于后续直接做单元测试。

### 4.2 改为“粘底滚动”

不要让滚动 effect 依赖整个 `turns` 数组。增加一个引用记录用户是否正在底部附近：

```typescript
const stickToBottomRef = useRef(true);

function handleStreamScroll() {
  const node = streamRef.current;
  if (!node) {
    return;
  }

  const distanceToBottom =
    node.scrollHeight - node.scrollTop - node.clientHeight;
  stickToBottomRef.current = distanceToBottom < 120;
}
```

在聊天容器上绑定：

```tsx
<section
  className="chat-stream-panel"
  ref={streamRef}
  onScroll={handleStreamScroll}
>
```

自动滚动仅在新对话内容出现且 `stickToBottomRef.current === true` 时执行。依赖项应使用最后一条消息的事件数、最后事件时间或结果，而不是整个 `turns`：

```typescript
const latestEvent = session.events.at(-1);

useEffect(() => {
  if (!stickToBottomRef.current) {
    return;
  }

  window.requestAnimationFrame(() => {
    const node = streamRef.current;
    node?.scrollTo({
      top: node.scrollHeight,
      behavior: "smooth"
    });
  });
}, [
  turns.length,
  session.events.length,
  latestEvent?.timestamp,
  session.result
]);
```

用户提交新任务时应主动恢复粘底：

```typescript
stickToBottomRef.current = true;
setTurns((previous) => [...previous, nextTurn]);
```

后续可增加“有新消息，回到底部”的浮动按钮，但不是修复本问题的必要项。

### 4.3 任务结束后停止定时轮询

当前轮询 effect 在 `sessionPath` 存在后会一直创建定时器。建议只在任务执行中启用定时器，空闲时只刷新一次：

```typescript
useEffect(() => {
  if (!sessionPath) {
    return;
  }

  refreshFiles().catch(handleRefreshError);

  if (!isRunning) {
    return;
  }

  const timer = window.setInterval(() => {
    refreshFiles().catch(handleRefreshError);
  }, 2500);

  return () => window.clearInterval(timer);
}, [isRunning, refreshFiles, sessionPath]);
```

可选进一步优化：监听 `tool_end` 中 `generate_markdown`、`convert_md_to_pdf` 的完成事件，只在这些事件后立即刷新文件列表。

## 5. 修改范围

| 文件 | 修改 |
| --- | --- |
| `src/hooks/useDeepAgentSession.ts` | 文件列表去重、轮询生命周期 |
| `src/App.tsx` | 粘底滚动、滚动依赖和提交行为 |
| `src/lib/outputFiles.ts` | 新增纯比较函数，可选 |
| `src/lib/outputFiles.test.ts` | 文件比较测试，需要引入 Vitest |

不需要修改后端 `/api/files` 或 WebSocket 消息格式。

## 6. 测试与验收

自动测试：

- 相同文件列表返回 `true`，并保持原数组引用。
- 文件新增、删除、大小或修改时间变化时返回 `false`。
- `pnpm --dir frontend build` 通过。

手动测试：

1. 任务运行期间向上滚动，等待至少 10 秒，窗口不能被拉回底部。
2. 停留在底部时出现新工具事件，窗口应继续自动跟随。
3. 向上滚动后出现新工具事件，窗口应保持当前位置。
4. 发送新任务时，窗口应自动回到底部。
5. 任务结束后等待 30 秒，不应再出现每 6 秒一次的 `/api/files` 请求。
6. 文件生成后，文件列表仍能正常刷新并出现下载入口。

验收标准：

- 文件列表无变化时，不产生新的 `files` 引用。
- 空闲轮询不会改变聊天滚动位置。
- 用户主动阅读历史内容时，不被打断。
- 新对话内容和最终回答仍能自动跟随。
- 文件产物刷新功能不回归。

## 7. 风险与回滚

- 粘底阈值过小会导致用户轻微滚动后停止跟随，建议使用 120px 左右并在浏览器中调整。
- 任务结束后若仍有文件异步落盘，可能晚于最后一次刷新；若存在该场景，再补充针对文件生成 `tool_end` 的刷新。
- 三项修改相互独立，出现问题时可分别回滚文件去重、滚动策略或轮询生命周期。

## 8. 推荐实施顺序

1. 先增加文件列表相等判断，消除无意义的状态更新。
2. 再将自动滚动改为粘底模式，解决用户阅读被打断的问题。
3. 最后调整轮询生命周期，降低空闲请求量。

前两步即可解决当前“聊天窗口反复回到底部”的直接问题；第三步用于减少无效网络请求和长期运行的定时器。

## 9. 当前实施状态

已完成：

- 新增 `src/lib/outputFiles.ts`，文件列表未变化时保留原数组引用。
- `useDeepAgentSession` 的文件轮询改为仅在任务执行期间定时运行，任务结束时刷新一次后停止。
- `App` 改为粘底滚动，仅当用户位于底部附近且出现新对话内容时自动跟随。
- 用户提交新任务时主动恢复粘底，新会话时重置滚动状态。
- 引入 Vitest，并新增文件比较单元测试。

验证结果：

- `npm --prefix frontend test`：3 项测试通过。
- `npm --prefix frontend run build`：TypeScript 与 Vite 构建通过。
- `git diff --check`：通过。

仍需在浏览器中手工验证向上滚动、实时事件跟随、任务结束停止轮询及文件生成后的下载入口。
