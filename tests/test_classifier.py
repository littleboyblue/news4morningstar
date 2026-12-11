import unittest

import classifier


class TestClassify(unittest.TestCase):
    def test_topic_title_hit(self):
        self.assertEqual(classifier.classify("国家发改委关于电价改革通知", ""), "电价与市场交易")
        self.assertEqual(classifier.classify("光伏发电项目并网通知", ""), "新能源与储能")

    def test_generic_meeting_is_other(self):
        self.assertEqual(classifier.classify("某行业会议在京召开", "会议强调合作"), "其他")

    def test_policy_doc_fallback(self):
        self.assertEqual(classifier.classify("关于做好2027年工作的通知", ""), "政策法规与规划")

    def test_telecom_not_misclassified_as_grid(self):
        # “电信网”中的“电网”不应命中电网分类/相关性
        self.assertEqual(classifier.classify("电信网建设情况通报", ""), "其他")
        self.assertFalse(classifier.is_power_related("电信网建设情况通报", ""))

    def test_power_related_by_title_and_body(self):
        self.assertTrue(classifier.is_power_related("风电装机规模创新高", ""))
        self.assertTrue(classifier.is_power_related("某地工作动态", "电力供应保障用电高峰"))
        self.assertFalse(classifier.is_power_related("某地工作动态", "会议强调安全与发展"))


class TestSummary(unittest.TestCase):
    def test_short_text_unchanged(self):
        self.assertEqual(classifier.make_summary("短摘要"), "短摘要")

    def test_long_text_truncated_at_sentence(self):
        text = "第一句话内容。" * 60
        summary = classifier.make_summary(text, limit=160)
        self.assertTrue(summary.endswith("。…") or summary.endswith("…"))
        self.assertLessEqual(len(summary), 162)

    def test_empty(self):
        self.assertEqual(classifier.make_summary(""), "")


if __name__ == "__main__":
    unittest.main()
