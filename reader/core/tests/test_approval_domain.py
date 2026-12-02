"""审批页就地改 domain（2026-12-02）。

背景：domain 是受控单继承分类法，取值只能来自 Meta/ontology.md 的「领域」表
（清单由 core.wiki.ontology_domains() 解析）。此前改 domain 只有一条路 —— 在审批
对话里打字说「把域改成…」。用户要求：审批草稿时能通过**选择 domain** 来做 domain
变更（下拉选受控清单，而不是手打易错的字符串）。

这一组钉四件事：
  1. 审批页工作区渲染出 domain 行，且当前草稿的 domain 是当前值；
  2. GET 编辑态返回受控 domain 清单的下拉（选项来自 ontology_domains()，不含
     清单外的值）；
  3. POST 走 wa.set("domain") 链：合法值落盘（frontmatter 变、正文不动、草稿
     文件名不变），清单外的值**拒收**且磁盘不动；
  4. 删页提案不显示 domain 行（页都要没了，改 domain 没有去处），与标签同口径。
"""
import shutil
import tempfile

from django.test import Client, TestCase, override_settings

from core import wiki_agent as wa
from core import wiki as wstore

DRAFT = """---
title: 草稿页
domain: {domain}
sources: [entry:9001]
updated: 2026-12-02
confidence: medium
tags: []
candidates: []
---

草稿正文。
"""


class ApprovalDomainViewTest(TestCase):
    """审批页：渲染 + GET 编辑态 + POST + 拒收 + 删页提案。"""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.tmp = tempfile.mkdtemp(prefix="diting-approval-domain-ui-")
        cls.ov = override_settings(WIKI_DIR=cls.tmp, ALLOWED_HOSTS=["testserver"])
        cls.ov.enable()
        cls.real_domains = wstore.ontology_domains()

    @classmethod
    def tearDownClass(cls):
        cls.ov.disable()
        shutil.rmtree(cls.tmp, ignore_errors=True)
        super().tearDownClass()

    def setUp(self):
        shutil.rmtree(self.tmp, ignore_errors=True)
        wstore.ensure_dirs()
        (wstore.root() / ".drafts").mkdir(parents=True, exist_ok=True)
        self.c = Client()
        self.draft = wstore.root() / ".drafts" / "demo.md"
        self.draft.write_text(DRAFT.format(domain="ai"), encoding="utf-8")

    def draft_domain(self):
        fm, _ = wstore.parse_front(self.draft.read_text(encoding="utf-8"))
        return str(fm.get("domain") or "").strip()

    def test_workarea_renders_domain_row(self):
        html = self.c.get("/wiki/approval").content.decode()
        self.assertIn("approval-domain", html, "审批工作区没有 domain 行")
        self.assertIn(">ai</code>", html, "当前草稿的 domain 没渲染出来")

    def test_get_edit_returns_controlled_select(self):
        html = self.c.get("/wiki/approval/domain?slug=demo").content.decode()
        self.assertIn("domain-select", html, "编辑态没有下拉选择框")
        self.assertIn('value="ai" selected', html, "当前 domain 没被选中")
        # 受控清单里的值都该出现
        for d in self.real_domains:
            self.assertIn('value="%s"' % d, html, "受控 domain %r 没进下拉" % d)

    def test_post_saves_domain(self):
        target = "invest" if "invest" in self.real_domains else self.real_domains[0]
        r = self.c.post("/wiki/approval/domain/save",
                        {"slug": "demo", "domain": target})
        self.assertEqual(r.status_code, 200)
        # ★ flash 走 HX-Trigger 响应头（前端 toast 显示），不在 HTML body 里
        self.assertIn("wikiFlash", r.headers.get("HX-Trigger", ""),
                      "成功没有 flash 提示")
        self.assertEqual(self.draft_domain(), target)

    def test_post_keeps_slug_and_body(self):
        """改 domain 只动 frontmatter：草稿文件名、正文都不变（与标题不同）。"""
        target = "ai"
        self.c.post("/wiki/approval/domain/save",
                    {"slug": "demo", "domain": target})
        self.assertTrue(self.draft.exists(), "改 domain 不该动草稿文件名")
        _, body = wstore.parse_front(self.draft.read_text(encoding="utf-8"))
        self.assertIn("草稿正文", body, "改 domain 动了正文")

    def test_post_rejects_out_of_ontology(self):
        """清单外的 domain 拒收，磁盘一个字节都不变。"""
        before = self.draft.read_text(encoding="utf-8")
        r = self.c.post("/wiki/approval/domain/save",
                        {"slug": "demo", "domain": "not-a-real-domain"})
        self.assertEqual(r.status_code, 200)
        self.assertIn("领域未改", r.content.decode(), "拒收没有可见提示")
        self.assertEqual(self.draft.read_text(encoding="utf-8"), before,
                         "拒收时磁盘被改了")

    def test_post_empty_domain_rejected(self):
        r = self.c.post("/wiki/approval/domain/save", {"slug": "demo", "domain": ""})
        self.assertEqual(r.status_code, 200)
        self.assertIn("领域未改", r.content.decode())

    def test_post_unknown_draft_404(self):
        r = self.c.post("/wiki/approval/domain/save",
                        {"slug": "nope", "domain": "ai"})
        self.assertEqual(r.status_code, 404)

    def test_post_never_writes_wiki_dir(self):
        p = wstore.root() / "wiki" / "ai" / "other.md"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("---\ntitle: 别的页\ndomain: ai\n---\n", encoding="utf-8")
        before = {x: x.read_bytes() for x in (wstore.root() / "wiki").rglob("*.md")}
        self.c.post("/wiki/approval/domain/save", {"slug": "demo", "domain": "ai"})
        after = {x: x.read_bytes() for x in (wstore.root() / "wiki").rglob("*.md")}
        self.assertEqual(before, after, "改 domain 动了 wiki/ —— 入库只能走审批")

    def test_delete_draft_has_no_domain_row(self):
        """删页提案不显示 domain 行：页要没了，改 domain 没有去处。"""
        self.draft.unlink()
        gone = wstore.root() / ".drafts" / "gone.md"
        gone.write_text(DRAFT.format(domain="ai").replace(
            "---\n\n草稿正文", "edits: gone\n---\n\n草稿正文"), encoding="utf-8")
        html = self.c.get("/wiki/approval").content.decode()
        self.assertIn('id="approval-workarea"', html)
        self.assertNotIn("approval-domain", html)
