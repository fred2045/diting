"""画像读取守卫（2026-11-27）：**读到空 ≠ 画像为空**。

事故形态：画像文件瞬时 IO 失败 / 路径错 → `read_profile()` 返回空串 →
指纹被算成空哈希 → 「画像变了」成立 → 从零重写出一份**没有画像**的 prompt
顶掉 active；下轮读成功又变一次，再重写一次。两次白烧钱，且中间那段时间
分级完全没有读者依据。
"""
from unittest import mock

from django.test import TestCase

from core import costreport as cr
from core import promptbuilder, promptspec
from core.models import FeedTriageConfig, TriagePrompt

FEED = 901


def _rule_fallback(*_a, **_kw):
    """让 build 走 0 token 的规则兜底，测试里不碰网络。"""
    return cr.ChatResult("", {}, "测试：跳过 LLM", False, None)


class ProfileReadGuardTest(TestCase):
    def setUp(self):
        FeedTriageConfig.objects.create(feed_id=FEED, l1_text="与读者核心关切无关的普通资讯")
        mock.patch.object(promptbuilder, "_generate", _rule_fallback).start()
        self.addCleanup(mock.patch.stopall)

    def _build(self, profile):
        """profile = (文本, mtime, 错误) —— 直接替换读盘结果。"""
        with mock.patch.object(promptspec, "read_profile", return_value=profile):
            return promptbuilder.build(FEED, feed_title="测试源")

    def test_read_failure_keeps_active_prompt(self):
        row, _ = self._build(("读者画像正文", "2026-11-23 09:12:58", ""))
        self.assertEqual(row.version, 1)

        # 读失败：不许动 active，也不许新建版本
        row2, _ = self._build(("", "", "缺失（测试）"))
        self.assertEqual(row2.version, 1)
        self.assertEqual(TriagePrompt.objects.filter(feed_id=FEED).count(), 1)
        self.assertEqual(TriagePrompt.objects.get(feed_id=FEED).status, "active")

    def test_empty_file_is_a_real_change(self):
        """文件**真的**被清空（读成功、内容为空）→ 该重建就重建，别拿守卫当挡箭牌。"""
        self._build(("读者画像正文", "2026-11-23 09:12:58", ""))
        row2, spec = self._build(("", "2026-11-27 10:00:00", ""))
        self.assertTrue(spec["profile_ok"])
        self.assertEqual(row2.version, 2)
        self.assertTrue(row2.spec_json["profile_hash"] == promptspec.EMPTY_HASH)

    def test_change_note_records_profile_hash(self):
        """画像换了但判据没动时，change_note 不能只写「无实质变化」。"""
        self._build(("读者画像 A", "t1", ""))
        row2, _ = self._build(("读者画像 B", "t2", ""))
        self.assertIn("画像", row2.change_note)
        self.assertNotEqual(row2.change_note, "无实质变化")


class ReadProfileTest(TestCase):
    def test_ok_flag_distinguishes_missing_from_blank(self):
        text, mtime, err = promptspec.read_profile()
        if err:
            self.assertEqual(text, "")
            self.assertFalse(promptspec.build_spec(FEED)["profile_ok"])
        else:
            self.assertTrue(text)
            self.assertTrue(mtime)
            self.assertTrue(promptspec.build_spec(FEED)["profile_ok"])
