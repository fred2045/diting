"""审批浮层候选卡 ⋯ 菜单逐条移走（2026-12-14）。

落点是 `views.approval_candidate_move`：按 to_kind 分流到两条**已有** core 路径
（并入页 → ingest.attach_candidates_to_page；并入草稿 → wa.set move）。本文件不
重测 core 那两条路径本身（另有 test_wiki_attach / test_wiki_draft_id），只钉：
  1. 工作区上下文给菜单造的两组目标：排除自己、同名各自保留并标注；
  2. 视图分流：page/draft 各自落到对的 core 函数、选中跟随、失败可见；
  3. 编译守卫：编译中不落盘。
每条结构断言都配一条可见文字断言，避免空集合假绿。
"""
import json
import shutil
import tempfile
from unittest.mock import patch

from django.template.loader import render_to_string
from django.test import TestCase, override_settings
from django.urls import reverse

from apps.wiki import views as wv
from core import ingest
from core import wiki as wstore
from core import wiki_agent as wa
from core import wiki_loop as wl
from core.models import IngestCandidate
from core.tests.test_wiki_attach import DRAFT
from core.tests.test_wiki_ui_step11 import UiBase, mk_cand, plain


def _draft(slug, cands, *, title=None, domain="ai", extra=""):
    box = wstore.root() / ".drafts"
    box.mkdir(parents=True, exist_ok=True)
    (box / (slug + ".md")).write_text(
        DRAFT.format(title=title or slug, body="旧结论",
                     cands=", ".join(str(i) for i in cands), extra=extra),
        encoding="utf-8")


def _page(slug, cands, *, title=None, domain="ai"):
    d = wstore.root() / "wiki" / domain
    d.mkdir(parents=True, exist_ok=True)
    (d / (slug + ".md")).write_text(
        "---\ntitle: %s\ndomain: %s\nsources: [entry:9101]\nupdated: 2026-11-09\n"
        "confidence: low\ntags: []\ncandidates: [%s]\n---\n\n旧正文\n"
        % (title or slug, domain, ", ".join(str(i) for i in cands)),
        encoding="utf-8")


class MoveBase(TestCase):
    """独立的临时 WIKI_DIR；草稿之间候选不重叠，避免守恒守卫误伤。"""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.tmp = tempfile.mkdtemp(prefix="diting-cand-move-")
        cls.ov = override_settings(WIKI_DIR=cls.tmp)
        cls.ov.enable()

    @classmethod
    def tearDownClass(cls):
        cls.ov.disable()
        shutil.rmtree(cls.tmp, ignore_errors=True)
        super().tearDownClass()

    def setUp(self):
        shutil.rmtree(self.tmp, ignore_errors=True)
        wstore.ensure_dirs()
        self.fd = None
        self.c1 = mk_cand("历史候选", sid="9101")
        self.c2 = mk_cand("留在源稿", sid="9102")
        self.c3 = mk_cand("被移走", sid="9103")
        # 已入库页：target-page 含一条历史候选
        _page("target-page", [self.c1.id], title="目标页")
        # 源稿 cur 两条（移走一条后还剩一条，满足 attach 的 keep 非空）；
        # 另一草稿 other 只含历史候选 c1（草稿间不重叠）。
        _draft("cur", [self.c2.id, self.c3.id], title="当前稿")
        _draft("other", [self.c1.id], title="另一份草稿")

    def tearDown(self):
        if self.fd is not None:
            ingest._unlock_compile(self.fd)
            self.fd = None
        ingest._clear_state()
        super().tearDown()

    def fm(self, slug):
        p = wstore.root() / ".drafts" / (slug + ".md")
        if not p.exists():
            return None
        return wstore.parse_front(p.read_text(encoding="utf-8"))

    def fake_polish(self, slug):
        info = wa.read("draft", slug)
        if not info.get("ok"):
            return False, info.get("err", "读不到")
        material = wl._authoritative_body(info)
        return wstore.set_polish(slug, "重编结论：%s" % slug, material)

    def post(self, **kw):
        data = {"slug": "cur", "cand_id": self.c3.id,
                "to_kind": "draft", "to": "other"}
        data.update(kw)
        with patch("core.wiki_loop._polish_one", side_effect=self.fake_polish):
            return self.client.post(reverse("wiki_approval_candidate_move"), data)


class TargetsTest(MoveBase):
    """两组目标列表：排除自己、同名各自保留且标注身份、merges 目标页不列。"""

    def test_two_groups_exclude_self_and_mark_same_name(self):
        # 同名：已入库页 ai-jia 与草稿 ai-jia 都存在（并入稿就叫目标页名）
        _draft("ai-jia", [self.c2.id], title="AI家", extra="merges: ai-jia\n")
        _page("ai-jia", [], title="AI家页")

        ctx = wv._approval_workarea_ctx("cur")
        self.assertTrue(ctx["ok"])
        pages = {t["slug"]: t for t in ctx["move_to_pages"]}
        drafts = {t["slug"]: t for t in ctx["move_to_drafts"]}
        # 页组：两张已入库页都在，同名那张打 has_draft
        self.assertEqual(set(pages), {"ai-jia", "target-page"})
        self.assertTrue(pages["ai-jia"]["has_draft"])
        self.assertFalse(pages["target-page"]["has_draft"])
        # 草稿组：排除自己 cur；同名 ai-jia 也保留，打 is_page
        self.assertEqual(set(drafts), {"other", "ai-jia"})
        self.assertTrue(drafts["ai-jia"]["is_page"])
        self.assertFalse(drafts["other"]["is_page"])

    def test_own_merge_target_page_is_excluded(self):
        """当前稿已声明并入某页：那页是「自己去处」，不作为移走目标。"""
        _draft("cur", [self.c2.id, self.c3.id], extra="merges: target-page\n")
        ctx = wv._approval_workarea_ctx("cur")
        pages = {t["slug"] for t in ctx["move_to_pages"]}
        self.assertNotIn("target-page", pages)

    def test_template_renders_two_labelled_groups(self):
        ctx = wv._approval_workarea_ctx("cur")
        html = render_to_string("wiki/_approval_workarea.html", ctx)
        self.assertIn("data-menu-toggle", html)
        self.assertIn("并入已入库页", html)
        self.assertIn("并入待审草稿", html)
        self.assertIn("[页] 目标页", plain(html))
        self.assertIn("[草稿] D", plain(html))
        # 自己不在菜单里：没有任何表单把 to 指向当前稿
        self.assertNotIn('name="to" value="cur"', html)


class MoveViewTest(MoveBase):
    """POST 分流：page → attach；draft → wa.set move；失败可见；守卫拦截。"""

    def test_move_to_draft_removes_candidate_from_source(self):
        r = self.post(to="other", to_kind="draft")
        self.assertEqual(r.status_code, 200)
        src_fm, _ = self.fm("cur")
        dst_fm, _ = self.fm("other")
        self.assertNotIn(self.c3.id, wstore._cand_ids(src_fm))
        self.assertIn(self.c3.id, wstore._cand_ids(dst_fm))
        self.assertIn("已把候选", json.loads(r["HX-Trigger"])["wikiFlash"]["msg"])

    def test_move_to_page_produces_merge_draft(self):
        r = self.post(to="target-page", to_kind="page")
        self.assertEqual(r.status_code, 200)
        merge_fm, _ = self.fm("target-page")
        self.assertIn(self.c3.id, wstore._cand_ids(merge_fm))
        self.assertEqual(str(merge_fm.get("merges") or ""), "target-page")
        self.assertIn("已把候选", json.loads(r["HX-Trigger"])["wikiFlash"]["msg"])

    def test_last_candidate_to_page_auto_merges_and_archives(self):
        """普通新页稿只剩这一条 → ⋯ 移走直接走整页并入（归档源稿、选中跟随）。

        此前 attach 的 keep 守卫弹「这份草稿只有这些候选…请用『改为并入』」，
        逼人在 ⋯ 和浮层按钮之间来回跳；分流后一条路走到底。
        """
        _draft("cur", [self.c3.id], title="当前稿")
        r = self.post(to="target-page", to_kind="page")
        self.assertEqual(r.status_code, 200)
        self.assertIsNone(self.fm("cur"), "源稿应已归档（整页并入语义）")
        merge_fm, _ = self.fm("target-page")
        self.assertIn(self.c3.id, wstore._cand_ids(merge_fm))
        self.assertEqual(str(merge_fm.get("merges") or ""), "target-page")
        # 选中跟随到并入稿：列表 OOB 刷回来了，源稿进归档目录。
        body = r.content.decode()
        self.assertIn('id="approval-list"', body)
        archived = list((wstore.root() / ".drafts" / ".discarded").glob("cur-*.md"))
        self.assertTrue(archived, "源稿应留在归档目录（留证据好回看）")
        self.assertIn("已把候选", json.loads(r["HX-Trigger"])["wikiFlash"]["msg"])

    def test_last_candidate_of_merge_draft_is_not_auto_merged(self):
        """已声明并入 A 的稿拆最后一条候选 → 不自动转整页并入（会撤销 A 的决定）。

        这类稿的文件本身就是 A 的并入稿，merge_draft_into 的 direction 闸会拒；
        分流保留 attach 原语义，给人看得见的拒绝，而不是悄悄改错目标。
        """
        _draft("cur", [self.c3.id], title="并入稿", extra="merges: target-page\n")
        r = self.post(to="target-page", to_kind="page")
        self.assertIn("未移走", r.content.decode())
        self.assertIsNotNone(self.fm("cur"), "已有去向的稿不能被归档掉")

    def test_bad_target_is_visible_not_toast(self):
        r = self.post(to="missing-page", to_kind="page")
        self.assertEqual(r.status_code, 200)
        self.assertIn("未移走", r.content.decode())
        src_fm, _ = self.fm("cur")
        self.assertIn(self.c3.id, wstore._cand_ids(src_fm))

    def test_self_target_rejected(self):
        body = self.post(to="cur", to_kind="draft").content.decode()
        self.assertIn("未移走", body)

    def test_compile_running_blocks_move(self):
        self.fd = ingest._try_lock_compile()
        assert self.fd is not None
        ingest._mark_running(phase="compile", n=1, skipped=0, source="")
        body = self.post(to="other", to_kind="draft").content.decode()
        self.assertIn("不能审批或编辑", body)
        src_fm, _ = self.fm("cur")
        self.assertIn(self.c3.id, wstore._cand_ids(src_fm))

    def test_last_candidate_move_archives_source_and_follows(self):
        """源稿候选全移走 → 归档，选中跟随目标草稿，列表 OOB 跟上。"""
        # 移走 cur（去掉它的 c2，只剩 c3），避免 c3 与 only 稿重复归属。
        _draft("cur", [self.c3.id], title="当前稿")
        r = self.post(slug="cur", to="other", to_kind="draft")
        body = r.content.decode()
        self.assertIsNone(self.fm("cur"), "源稿应已被归档")
        self.assertIn('id="approval-list"', body)
        self.assertIn("另一份草稿", body)
