"""候选「复制」（一候选多页，2026-11-30）。

复制件用 `-copy` 后缀挂在目标页 candidates：`305` = 主编件，`305-copy` = 镜像。
真值是 SQLite 候选本身（理解甲），页面永远是引用。覆盖：
  1. 解析层：裸 id / 后缀显式拆分，守恒按裸 id、重复归属只看主编件；
  2. copy_into：复制到已入库页 / 草稿（D 编号 + slug），源稿保留、目标得镜像、幂等；
  3. polish 素材：复制件按裸 id 取内容、展示保留后缀、守卫对齐；
  4. 转正：主编页删除/退稿后，确定性地把一个 copy 转正，候选不被废弃；
  5. cross_page：copy 跨页是合法共享，不报重复。
"""
import shutil
import tempfile
from unittest.mock import patch

from django.test import TestCase, override_settings
from django.utils import timezone

from core import ingest
from core import wiki as wstore
from core import wiki_agent as wa
from core import wiki_loop as wl
from core.models import IngestCandidate

PAGE = """---
title: {title}
domain: {domain}
sources: [entry:1001]
updated: 2026-11-09
confidence: low
tags: [t]
candidates: [{cands}]
---

{body}
"""

DRAFT = """---
title: {title}
domain: ai
sources: [report:daily-abc]
updated: 2026-11-11
confidence: medium
tags: [t]
candidates: [{cands}]
---

{body}
"""


class CopyBase(TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.tmp = tempfile.mkdtemp(prefix="diting-copy-")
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
        self.c1 = self.mk_cand("判断一")
        self.c2 = self.mk_cand("判断二")
        self.c3 = self.mk_cand("判断三")

    def mk_cand(self, claim):
        return IngestCandidate.objects.create(
            batch="t", source_type="report", source_id="daily-abc",
            kind="surprise", claim=claim, quote=claim, quote_from="mine",
            domain="ai", confidence="medium", status="pending",
            published_at=timezone.now())

    def mk_page(self, slug, body, refs, *, title=None, domain="ai"):
        d = wstore.root() / "wiki" / domain
        d.mkdir(parents=True, exist_ok=True)
        (d / (slug + ".md")).write_text(
            PAGE.format(title=title or slug, domain=domain, body=body,
                        cands=", ".join(str(i) for i in refs)),
            encoding="utf-8")

    def mk_draft(self, slug, body, refs, *, title=None):
        box = wstore.root() / ".drafts"
        box.mkdir(parents=True, exist_ok=True)
        (box / (slug + ".md")).write_text(
            DRAFT.format(title=title or slug, body=body,
                         cands=", ".join(str(i) for i in refs)),
            encoding="utf-8")

    def fm(self, slug):
        p = wstore.root() / ".drafts" / (slug + ".md")
        if not p.exists():
            return None
        return wstore.parse_front(p.read_text(encoding="utf-8"))

    def fake_polish(self, slug):
        info = wa.read("draft", slug)
        material = wl._authoritative_body(info)
        return wstore.set_polish(slug, "重编结论：" + slug, material)

    def copy(self, cands, to, src="src", polish=None):
        if polish is None:
            polish = self.fake_polish
        with patch("core.wiki_loop._polish_one", side_effect=polish):
            return ingest.copy_candidates_to_page(src, cands, to)


class ParseTest(CopyBase):
    def test_parse_ref_explicit(self):
        self.assertEqual(wstore.parse_candidate_ref(305), (305, ""))
        self.assertEqual(wstore.parse_candidate_ref("305"), (305, ""))
        self.assertEqual(wstore.parse_candidate_ref("305-copy"), (305, "copy"))
        self.assertEqual(wstore.parse_candidate_ref("305x"), (0, ""))

    def test_id_views(self):
        fm = {"candidates": [self.c1.id, f"{self.c2.id}-copy"]}
        self.assertEqual(wstore._cand_ids(fm), [self.c1.id, self.c2.id],
                         "守恒/幂等按裸 id，复制件并入")
        self.assertEqual(wstore.primary_cand_ids(fm), [self.c1.id],
                         "重复归属只看主编件")
        self.assertEqual(wstore.copy_cand_ids(fm), [self.c2.id])
        self.assertEqual(wstore._cand_refs(fm), [self.c1.id, f"{self.c2.id}-copy"])


class CopyToPageTest(CopyBase):
    def setUp(self):
        super().setUp()
        self.mk_page("target-a", "旧结论", [self.c1.id], title="目标页A")
        self.mk_draft("src", "源稿结论", [self.c2.id, self.c3.id])

    def test_copy_keeps_source_and_adds_suffix(self):
        ok, payload = self.copy([self.c2.id], "target-a")
        self.assertTrue(ok, payload)
        self.assertEqual(payload["target_kind"], "page")
        self.assertEqual(payload["draft"], "target-a")
        self.assertEqual(payload["added"], [self.c2.id])
        # 源稿一条不动
        fm, _ = self.fm("src")
        self.assertEqual(wstore._cand_ids(fm), [self.c2.id, self.c3.id])
        # 目标并入稿：原有 c1 主编 + c2-copy 镜像
        tfm, _ = self.fm("target-a")
        self.assertEqual(wstore._cand_ids(tfm), [self.c1.id, self.c2.id])
        self.assertIn(f"{self.c2.id}-copy", [str(x) for x in tfm["candidates"]])
        self.assertEqual(str(tfm.get("merges") or "").strip(), "target-a")

    def test_copy_is_idempotent(self):
        self.assertTrue(self.copy([self.c2.id], "target-a")[0])
        ok, payload = self.copy([self.c2.id], "target-a")
        self.assertFalse(ok, payload)
        self.assertIn("已经有", str(payload))

    def test_copy_to_draft_by_slug(self):
        self.mk_draft("d2", "另一份草稿", [self.c1.id])
        wstore.ensure_draft_ids()
        ok, payload = self.copy([self.c3.id], "d2")
        self.assertTrue(ok, payload)
        self.assertEqual(payload["target_kind"], "draft")
        self.assertEqual(payload["draft"], "d2")
        fm, _ = self.fm("d2")
        self.assertIn(f"{self.c3.id}-copy", [str(x) for x in fm["candidates"]])
        # 源稿保留
        sfm, _ = self.fm("src")
        self.assertIn(self.c3.id, wstore._cand_ids(sfm))

    def test_copy_to_draft_by_d_number(self):
        self.mk_draft("d2", "另一份草稿", [self.c1.id])
        wstore.ensure_draft_ids()
        fm2, _ = self.fm("d2")
        did = fm2.get(wstore.DRAFT_ID_FM)
        ok, payload = self.copy([self.c3.id], f"D{did}")
        self.assertTrue(ok, payload)
        self.assertEqual(payload["draft"], "d2")


class PolishTest(CopyBase):
    def test_material_renders_copy_with_suffix_and_guard_aligns(self):
        self.mk_page("target-a", "旧结论", [self.c1.id], title="目标页A")
        self.mk_draft("src", "源稿", [self.c2.id])
        self.assertTrue(self.copy([self.c2.id], "target-a")[0])
        info = wa.read("draft", "target-a")
        material = wl._authoritative_body(info)
        self.assertIn(f"#{self.c2.id}-copy", material)
        self.assertIn("复制件", material)
        self.assertIn(self.c2.claim, material)
        # 守卫：素材里的裸 id 与 frontmatter 裸 id 对齐
        self.assertEqual(wstore._listed_ids(material),
                         wstore._cand_ids(info["fm"]))
        ok, why = wstore.set_polish("target-a", "新结论", material)
        self.assertTrue(ok, why)

    def test_trace_rows_marks_copy(self):
        rows = wa.trace_rows([self.c1.id, f"{self.c2.id}-copy"])
        flat = [r for g in rows["groups"] for r in g["rows"]]
        by_id = {r["cand_id"]: r for r in flat}
        self.assertFalse(by_id[self.c1.id]["is_copy"])
        self.assertTrue(by_id[self.c2.id]["is_copy"])


class PanelBadgeTest(CopyBase):
    """审批工作区：复制进已入库页的候选要同时标「新增」和「复制」。

    ★ 用户实测（2026-11-30）：`copy_into(#463 → 《AI数学》)` 之后，目标并入稿里
      那条既没有新增高亮、也没有复制标记。根因是 `info["candidates"]` 返回原始
      引用（`"463-copy"` 字符串）而卡片 id 是裸 int，集合差永远空。
      这里同时钉住两件事：① 逐条 is_new / is_copy 判据；② 模板真的把两个字
      画出来了（结构断言配可见文字断言，避免空集合假绿）。
    """

    def test_copy_in_merge_draft_is_new_and_marked_copy(self):
        from apps.wiki import views as wv
        from django.template.loader import render_to_string

        self.mk_page("target-a", "旧结论", [self.c1.id], title="目标页A")
        self.mk_draft("src", "源稿", [self.c2.id])
        ok, payload = self.copy([self.c2.id], "target-a")
        self.assertTrue(ok, payload)

        ctx = wv._approval_workarea_ctx("target-a")
        self.assertTrue(ctx["ok"], ctx.get("err"))
        # 计数：本批新增 1（复制件）、历史 1（目标页原有主编件）
        self.assertEqual(ctx["merge_new_n"], 1)
        self.assertEqual(ctx["merge_hist_n"], 1)
        self.assertEqual(ctx["copy_n"], 1, "提示行要能说出「其中 1 条是复制件」")
        by_id = {c["cand_id"]: c for c in ctx["candidate_detail"]}
        self.assertFalse(by_id[self.c1.id]["is_new"], "历史候选不该标新增")
        self.assertFalse(by_id[self.c1.id]["is_copy"])
        self.assertTrue(by_id[self.c2.id]["is_new"], "复制进来的必须标新增")
        self.assertTrue(by_id[self.c2.id]["is_copy"], "复制件必须带复制标记")

        html = render_to_string("wiki/_approval_workarea.html", ctx)
        self.assertIn("badge-new", html)
        self.assertIn("copy-badge", html)
        self.assertIn("复制", html)

    def test_copy_into_pending_draft_marks_copy_without_merge_target(self):
        """复制到待审批草稿：没有 target_page，复制标记照样要出。"""
        from apps.wiki import views as wv

        self.mk_draft("src", "源稿", [self.c2.id])
        self.mk_draft("d2", "另一份草稿", [self.c1.id])
        ok, payload = self.copy([self.c2.id], "d2")
        self.assertTrue(ok, payload)

        ctx = wv._approval_workarea_ctx("d2")
        by_id = {c["cand_id"]: c for c in ctx["candidate_detail"]}
        self.assertTrue(by_id[self.c2.id]["is_copy"])
        self.assertFalse(by_id[self.c1.id]["is_copy"])
        # 普通稿（无 merges/edits）不算「本批新增」——新增只在并入/替换语境有意义
        self.assertEqual(ctx["merge_new_n"], 0)


class PromoteTest(CopyBase):
    def test_delete_primary_page_promotes_copy_not_discard(self):
        # 主编页 hp 持 c1；另一页 hp2 持 c1-copy 镜像
        self.mk_page("hp", "主编页", [self.c1.id], title="主编")
        self.mk_page("hp2", "镜像页", [f"{self.c1.id}-copy"], title="镜像")
        self.mk_draft("del-hp", "", [self.c1.id], title="删主编")
        # 造删页稿：edits 空形态
        box = wstore.root() / ".drafts" / "del-hp.md"
        text = box.read_text(encoding="utf-8")
        fm, body = wstore.parse_front(text)
        fm["edits"] = "hp"
        fm["candidates"] = []
        head = "---\n" + "\n".join(f"{k}: {v}" for k, v in fm.items()) + "\n---\n"
        box.write_text(head + body, encoding="utf-8")
        wstore.approve("del-hp")
        # 主编页已删，镜像转正
        self.assertFalse((wstore.root() / "wiki" / "ai" / "hp.md").exists())
        hp2 = (wstore.root() / "wiki" / "ai" / "hp2.md").read_text(encoding="utf-8")
        self.assertIn(f"candidates: [{self.c1.id}]", hp2,
                      "c1-copy 转正为 c1 主编")
        self.assertNotEqual(IngestCandidate.objects.get(id=self.c1.id).status,
                            "discarded", "有 copy 镜像的候选随删页转正，不被废弃")

    def test_promote_is_deterministic_first_copy(self):
        self.mk_page("p", "主编", [self.c1.id])
        self.mk_draft("b", "镜像B", [f"{self.c1.id}-copy"])
        self.mk_draft("a", "镜像A", [f"{self.c1.id}-copy"])
        # 删除主编页
        (wstore.root() / "wiki" / "ai" / "p.md").unlink()
        promoted = wstore.promote_copy_on_removal([self.c1.id])
        self.assertEqual(len(promoted), 1, "只转正一个")
        # 扫描顺序按文件名：.drafts/a.md 先于 b.md
        self.assertIn("a.md", promoted[next(iter(promoted))])

    def test_discard_primary_draft_promotes_copy(self):
        self.mk_draft("src", "主编稿", [self.c1.id])
        self.mk_draft("mirror", "镜像稿", [f"{self.c1.id}-copy"])
        rep = {}
        wstore.discard("src", "退主编稿", sync_report=rep)
        self.assertEqual(rep.get("promoted_copies") or {},
                         {self.c1.id: ".drafts/mirror.md"})
        fm, _ = self.fm("mirror")
        self.assertEqual(wstore._cand_ids(fm), [self.c1.id],
                         "c1-copy 转正为 c1 主编")
        self.assertNotEqual(IngestCandidate.objects.get(id=self.c1.id).status,
                            "discarded")


class SetPreservesCopyTest(CopyBase):
    """`set` / `merge_into` 只是**搬引用**，不许把 `-copy` 洗成主编件。

    ★ 这是 2026-11-30 的收尾项：拆页/合并/并入都按裸 id 重写 frontmatter，
      若照裸 id 拼 `candidates:`，复制件会静默升格成主编件 —— 一候选两主编，
      且「这条是复制来的」永久丢失。写回必须照搬来源页的原始引用。
    """

    def test_split_keeps_copy_suffix(self):
        self.mk_draft("d", "带镜像", [self.c1.id, f"{self.c2.id}-copy"])
        self.mk_draft("d9", "另一稿", [self.c3.id])
        ok, payload = wa.set("candidates", {"from": "d", "to": "d9",
                                            "move": [self.c1.id]})
        self.assertTrue(ok, payload)
        fm, _ = self.fm("d")
        self.assertEqual([str(x) for x in fm["candidates"]],
                         [f"{self.c2.id}-copy"], "留下的镜像保后缀")
        fm9, _ = self.fm("d9")
        self.assertEqual(wstore._cand_ids(fm9), [self.c3.id, self.c1.id])

    def test_merge_keeps_copy_suffix(self):
        self.mk_draft("a", "A", [self.c1.id, f"{self.c2.id}-copy"])
        self.mk_draft("b", "B", [self.c1.id])
        ok, payload = wa.set("merge", {"pages": ["a", "b"], "to": "m"})
        self.assertTrue(ok, payload)
        fm, _ = self.fm("m")
        self.assertEqual([str(x) for x in fm["candidates"]],
                         [str(self.c1.id), f"{self.c2.id}-copy"],
                         "主编件优先、镜像保后缀")

    def test_merge_into_keeps_copy_in_source(self):
        self.mk_page("target-a", "旧", [self.c3.id])
        self.mk_draft("src", "源", [self.c1.id, f"{self.c2.id}-copy"])
        with patch("core.wiki_loop._polish_one", side_effect=self.fake_polish):
            ok, payload = ingest.attach_candidates_to_page(
                "src", [self.c1.id], "target-a")
        self.assertTrue(ok, payload)
        fm, _ = self.fm("src")
        self.assertEqual([str(x) for x in fm["candidates"]],
                         [f"{self.c2.id}-copy"], "并入是搬引用，源稿镜像保后缀")

    def test_unrelated_set_not_blocked_by_legit_copy(self):
        # d1 主编 c1、d2 是 c1 的镜像：合法的「一候选多页」
        self.mk_draft("d1", "主编稿", [self.c1.id])
        self.mk_draft("d2", "镜像稿", [f"{self.c1.id}-copy", self.c2.id])
        self.mk_draft("d3", "无关稿", [self.c3.id])
        # 对**无关**的 d3 拆页：守卫不能把 d1/d2 的合法共享当成「重复归属」
        ok, payload = wa.set("candidates", {"from": "d3", "to": "d4",
                                            "move": [self.c3.id]})
        self.assertTrue(ok, payload)
        fm4, _ = self.fm("d4")
        self.assertEqual(wstore._cand_ids(fm4), [self.c3.id])

    def test_split_primary_into_mirror_page_promotes(self):
        # 主编件被拆进「已经挂着它镜像」的那页：镜像就地转正，不留无主编的候选
        self.mk_draft("d1", "主编稿", [self.c1.id])
        self.mk_draft("d2", "镜像稿", [f"{self.c1.id}-copy"])
        ok, payload = wa.set("candidates", {"from": "d1", "to": "d2",
                                            "move": [self.c1.id]})
        self.assertTrue(ok, payload)
        fm2, _ = self.fm("d2")
        self.assertEqual([str(x) for x in fm2["candidates"]], [str(self.c1.id)])

    def test_two_primaries_still_rejected(self):
        self.mk_draft("d1", "主编稿", [self.c1.id])
        self.mk_draft("d2", "又一个主编", [self.c1.id])
        self.mk_draft("d3", "无关稿", [self.c2.id])
        ok, payload = wa.set("candidates", {"from": "d3", "to": "d4",
                                            "move": [self.c2.id]})
        self.assertFalse(ok, payload)
        self.assertIn("同时出现在多页", str(payload))


class CrossPageTest(CopyBase):
    def test_copy_across_pages_is_not_reported_as_duplicate(self):
        self.mk_page("hp", "主编", [self.c1.id])
        self.mk_draft("d", "带镜像的草稿", [f"{self.c1.id}-copy"])
        drafts = wstore.list_drafts()
        dup = wstore._cross_page_candidates(drafts)
        self.assertEqual(dup, [], "复制件跨页是合法共享，不报重复")

    def test_two_primary_pages_are_reported(self):
        self.mk_page("hp", "主编", [self.c1.id])
        self.mk_draft("d", "又一个主编", [self.c1.id])
        dup = wstore._cross_page_candidates(wstore.list_drafts())
        self.assertTrue(any(x["candidate"] == self.c1.id for x in dup),
                        "同一裸 id 的主编件两页仍是真重复")
