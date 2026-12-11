import os
import unittest
from unittest import mock

import llm_classifier as L


class FakeResponse:
    def __init__(self, content=None, status_code=200, text=""):
        self._content = content
        self.status_code = status_code
        self.text = text

    def json(self):
        return {"choices": [{"message": {"content": self._content}}]}


class TestLLMClassifier(unittest.TestCase):
    def setUp(self):
        L._reset_state_for_tests()
        self._env = mock.patch.dict(os.environ, {"LLM_API_KEY": "test-key"})
        self._env.start()

    def tearDown(self):
        self._env.stop()
        L._reset_state_for_tests()

    def test_analyze_all_parses_json(self):
        content = ('{"category": "电价与市场交易", "guidance_level": "高", '
                   '"guidance_reason": "创造软件市场机会"}')
        with mock.patch.object(L.requests, "post",
                               return_value=FakeResponse(content)) as post:
            category, level, reason = L.analyze_all("电价改革通知", "正文")
        self.assertEqual((category, level), ("电价与市场交易", "高"))
        self.assertEqual(reason, "创造软件市场机会")
        self.assertEqual(post.call_count, 1)  # 一次请求完成两项任务
        # 请求体确实是一个合并 system prompt
        sent = post.call_args.kwargs["json"]["messages"][0]["content"]
        self.assertIn("任务一", sent)
        self.assertIn("任务二", sent)

    def test_analyze_all_partial_fields(self):
        content = '{"category": "乱分类", "guidance_level": "中", "guidance_reason": "仅供参考"}'
        with mock.patch.object(L.requests, "post", return_value=FakeResponse(content)):
            category, level, reason = L.analyze_all("某动态", "正文")
        self.assertIsNone(category)  # 调用方据此单独回退关键词
        self.assertEqual((level, reason), ("中", "仅供参考"))

    def test_fallback_to_keyword_when_llm_down(self):
        with mock.patch.object(L.requests, "post",
                               return_value=FakeResponse(status_code=500, text="err")) as post, \
                mock.patch.object(L, "_load_key", return_value="test-key"):
            category, level, reason = L.classify_and_guidance("电价改革重要通知", "正文")
        self.assertEqual(category, "电价与市场交易")  # 关键词回退
        self.assertIsNone(level)
        self.assertEqual(post.call_count, 3)  # 首次 + 2 次重试
        with L._state_lock:
            self.assertEqual(L._consecutive_failures, 1)  # 按逻辑调用计数，非按次请求

    def test_circuit_breaker_opens_after_five_failures(self):
        with mock.patch.object(L.requests, "post",
                               return_value=FakeResponse(status_code=503, text="err")):
            for _ in range(5):
                L.analyze_guidance("标题示例", "正文")
        with mock.patch.object(L.requests, "post") as post:
            self.assertEqual(L.classify_llm("标题示例", "正文"), None)
            post.assert_not_called()  # 熔断中直接回退，不再发请求

    def test_no_key_returns_none_without_http(self):
        with mock.patch.object(L, "_load_key", return_value=None), \
                mock.patch.object(L.requests, "post") as post:
            self.assertEqual(L.analyze_guidance("标题", "正文"), (None, None))
            post.assert_not_called()

    def test_classify_smart_does_not_cache_keyword_fallback(self):
        with mock.patch.object(L, "classify_llm", side_effect=[None, "安全监管"]) as llm:
            env = mock.patch.dict(os.environ, {"CLASSIFY_MODE": "llm"})
            with env:
                first = L.classify_smart("某会议召开", "")
                second = L.classify_smart("某会议召开", "")
        self.assertEqual(first, "其他")       # 关键词结果（不缓存）
        self.assertEqual(second, "安全监管")  # LLM 恢复后立即生效
        self.assertEqual(llm.call_count, 2)

    def test_keyword_mode_skips_llm_classify(self):
        with mock.patch.dict(os.environ, {"CLASSIFY_MODE": "keyword"}), \
                mock.patch.object(L, "classify_llm") as llm:
            self.assertEqual(L.classify_smart("电价改革通知", ""), "电价与市场交易")
            llm.assert_not_called()


class TestParseHelpers(unittest.TestCase):
    def test_parse_combined_tolerates_surrounding_text(self):
        out = L._parse_combined('好的，{"category":"其他","guidance_level":"低","guidance_reason":"无关"}')
        self.assertEqual(out, ("其他", "低", "无关"))

    def test_parse_combined_rejects_garbage(self):
        self.assertIsNone(L._parse_combined("这不是 JSON"))
        self.assertIsNone(L._parse_combined('{"category":"x","guidance_level":"y"}'))


if __name__ == "__main__":
    unittest.main()
