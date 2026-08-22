import unittest

from app.normalizer import extract_token_usage, extract_user_prompts


class ExtractUserPromptsTests(unittest.TestCase):
    def test_extracts_only_user_messages_from_chat_input(self):
        observation = {
            "id": "obs-1", "traceId": "trace-1", "sessionId": "session-1", "userId": "user-1",
            "input": {"messages": [
                {"role": "system", "content": "You are a reviewer"},
                {"role": "user", "content": "请检查性能问题"},
                {"role": "assistant", "content": "我会检查"},
                {"role": "tool", "content": "tool output"},
                {"role": "human", "content": [{"type": "text", "text": "继续执行"}]},
            ]},
        }
        prompts = extract_user_prompts(observation)
        self.assertEqual([item.content for item in prompts], ["请检查性能问题", "继续执行"])
        self.assertEqual([item.user_id for item in prompts], ["user-1", "user-1"])

    def test_unknown_role_is_never_treated_as_user_input(self):
        prompts = extract_user_prompts({"id": "obs-1", "userId": "user-1", "input": "AI generated summary"})
        self.assertEqual(prompts, [])

    def test_top_level_explicit_user_role_is_accepted(self):
        prompts = extract_user_prompts({"id": "obs-1", "userId": "user-1", "role": "user", "input": "修复上述问题"})
        self.assertEqual(len(prompts), 1)
        self.assertEqual(prompts[0].content, "修复上述问题")

    def test_codex_turn_root_input_is_a_trusted_user_prompt(self):
        prompts = extract_user_prompts({
            "id": "obs-1", "userId": "user-1", "sessionId": "session-1",
            "type": "AGENT", "name": "Codex Turn", "input": "把下载文件名改成日期加用户",
            "metadata": {"codex.turn_id": "turn-1", "codex.thread_id": "thread-1"},
        })
        self.assertEqual(len(prompts), 1)
        self.assertEqual(prompts[0].source, "trusted_codex_turn_input")

    def test_generation_with_same_text_is_not_trusted_without_codex_turn_metadata(self):
        prompts = extract_user_prompts({
            "id": "obs-1", "userId": "user-1", "type": "GENERATION", "name": "LLM",
            "input": "把下载文件名改成日期加用户",
            "metadata": {"codex.step_index": 1},
        })
        self.assertEqual(prompts, [])

    def test_normalizes_langfuse_usage_details(self):
        usage = extract_token_usage({
            "usageDetails": {
                "input": 20,
                "output": 40,
                "total": 145,
                "inputDetails": {"cacheRead": 80},
                "outputDetails": {"reasoning": 5},
            }
        })
        self.assertEqual(usage, {
            "input_tokens": 100, "cached_input_tokens": 80, "output_tokens": 40,
            "reasoning_output_tokens": 5, "total_tokens": 145,
        })


if __name__ == "__main__":
    unittest.main()
