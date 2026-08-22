# `langfuse-assessment-input/1.0` 数据契约

`GET /api/v1/users/{user_id}/export` 返回按用户、时间窗口整合的数据。它是给 `vibecoding-assessor` 或其 Langfuse 适配器使用的机器输入，不是给终端用户直接展示的报告。

## 与评估器字段的对应关系

| 评估所需信息 | 导出字段 | 来源与口径 |
| --- | --- | --- |
| 真实用户 Prompt | `sessions[].user_prompts[]` | 仅角色明确为 `user` / `human` / `end_user` 的输入；保留时间、session、trace、observation 关联 ID。 |
| 会话、记录规模 | `session_aggregates.session_files`、`records` | 基于所有已归属给该 `user_id` 的 observation，不因为没有 Prompt 而丢弃 session。 |
| 输入、缓存、输出、推理、总 Token | `session_aggregates.token_fields` 和 `sessions[].token_fields` | 统一为 `input_tokens`、`cached_input_tokens`、`output_tokens`、`reasoning_output_tokens`、`total_tokens` 五字段。 |
| Token 价值过程信号 | `process_events`、`tool_categories`、`tool_outcomes` | 提供 Change、测试/验证、读取、Shell、Agent、Skill、Web/MCP 等安全类别和结果状态。 |
| 模型与时间线 | `process_events[].model`、`start_time`、`end_time` | 用于按模型和会话阶段诊断，不用于跨模型直接比较。 |
| 代码生成线索 | `process_events[].code_generation_candidate`、`output_characters`、`tool_category=change` | 表示可能出现模型输出或变更动作；不把输出长度当作代码行数或生产率。 |
| 失败/中断线索 | `process_events[].status`、`level`、`status_message_present` | 只依据 Langfuse 显式状态，不从 AI 文本主观推断失败原因。 |
| 工具明细 | `tool_names`、`tool_categories` | 不导出参数、命令或工具返回正文。 |

## 隐私边界

导出默认不携带 Assistant 原文、工具参数、工具返回、生成代码或原始 metadata 值；这些原始 observation 仅保留在服务端 SQLite，供经过授权的受控排查使用。用户 Prompt 是例外，因为它是能力评估的直接证据。

## Langfuse 采集端前提

采集端必须在每条关联 observation 上传稳定的 `userId`、`sessionId`，并以消息结构或 metadata 提供可靠角色。没有 `userId` 的内容无法安全归属到个人；没有角色的文本不会进入 Prompt 分析。唯一的来源特例是 Codex OpenTelemetry 根 observation：当 `type=AGENT`、`name=Codex Turn` 且 metadata 同时具有 `codex.turn_id`、`codex.thread_id` 时，其 root `input` 被标记为 `trusted_codex_turn_input`；同 trace 的 LLM Generation 副本不会计入。Langfuse 中未发送的 CI、Git diff、代码行或人工验收数据也不会被服务伪造为已采集。

对于 Codex/Claude 会话采集，推荐为每条真实用户输入额外写入一个 `EVENT` observation，例如 `name=user_prompt`，并使用下列任一结构：

```json
{"role":"user","content":"用户实际输入的 Prompt"}
```

或：

```json
{"messages":[{"role":"user","content":"用户实际输入的 Prompt"}]}
```

同时携带同一 `userId`、`sessionId`、`traceId`。不要仅把整轮 Agent 的拼接上下文写到 `AGENT` 或 `GENERATION` 的 `input` 中；其中通常混有系统提示、工具输出和 AI 内容，无法作为个人 Prompt 证据。
