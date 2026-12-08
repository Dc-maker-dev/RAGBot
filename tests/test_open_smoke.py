# -*- coding: utf-8 -*-
"""不依赖私有语料的冒烟测试：装完依赖就能跑。"""
from pathlib import Path

from ragbot.chunkers import heading_tree
from ragbot.doc_type import classify
from ragbot.profiles import resolve_by_type


def test_profiles_load():
    for kind in ("policy_notice", "literary", "legal_contract", "technical_doc", "textbook", "academic_paper", "tabular"):
        profile = resolve_by_type(kind)
        assert profile is not None and profile.id == kind
        assert callable(profile.chunker())


def test_markdown_heading_chunks():
    text = "# 第一章\n这是第一段。\n## 第一节\n这是第二节的内容。\n"
    chunks = heading_tree(text, max_chars=50, overlap=0)
    assert chunks
    assert any("第一章" in " ".join(c.meta.get("heading_path", [])) for c in chunks)


def test_academic_pdf_classifier():
    text = "\n".join([
        "# Summary",
        "Background is described here with enough detail for the classifier.",
        "# Introduction",
        "Risk factors and outcomes are introduced with prior evidence.",
        "# Methods",
        "We used a systematic analysis with cohort data and confidence intervals.",
        "# Results",
        "Estimates are reported with uncertainty intervals for each location.",
        "# Discussion",
        "Limitations and future directions are discussed in the paper.",
        "doi: 10.1016/S0140-6736(24)00933-4",
    ])
    result = classify("paper.pdf", text)
    assert result.type == "academic_paper" and result.confidence >= 0.6


def test_accounts_register_login(tmp_path, monkeypatch):
    monkeypatch.setenv("RAGBOT_AUTH_DB", str(tmp_path / "auth.sqlite"))
    from ragbot import accounts

    accounts.reset()
    accounts.create_admin("admin@example.com", "admin-pass-123")
    code = accounts.issue_invite("smoke")
    user, token = accounts.register(code, "member@example.com", "member-pass-123")
    assert user.email == "member@example.com" and token
    assert accounts.resolve(token).email == "member@example.com"
    accounts.reset()


def test_knowledge_base_isolation_matrix():
    from types import SimpleNamespace
    from design_crane.serve import _kb_allowed
    from ragbot.kb import KBMeta

    alice = SimpleNamespace(id="alice", is_admin=False)
    bob = SimpleNamespace(id="bob", is_admin=False)
    admin = SimpleNamespace(id="root", is_admin=True)
    private = KBMeta(kb_id="p", path=".", owner="alice", shared=False)
    shared = KBMeta(kb_id="s", path=".", owner="alice", shared=True)
    legacy = KBMeta(kb_id="l", path=".")
    assert _kb_allowed(private, alice, write=True)
    assert _kb_allowed(private, alice) and not _kb_allowed(private, bob)
    assert _kb_allowed(shared, bob) and not _kb_allowed(shared, bob, write=True)
    assert not _kb_allowed(legacy, alice) and _kb_allowed(legacy, admin)
