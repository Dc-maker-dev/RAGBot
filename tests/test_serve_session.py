# -*- coding: utf-8 -*-
"""网页端会话记忆接线（2026-12-10）。

`ragbot.flow.answer(session=...)` 早就支持"那广东呢"这种省略追问，
但 `design_crane/serve.py` 的 `/api/ask` 一直没把会话传下去——网页里
每一问都是独立的。这里盯三件事：

1. 同一用户 + 同一会话 id，第二问接住第一问的地区/年度/事项；
2. 换一个用户或换一个会话 id，不能串记忆；
3. 前端没带 session id 时，行为保持单轮不变。
"""
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from design_crane import serve
from ragbot.contracts import Verdict


USER_A = SimpleNamespace(id="u-session-a", email="a@example.com", is_admin=True)
USER_B = SimpleNamespace(id="u-session-b", email="b@example.com", is_admin=True)


def _handlers():
    from ragbot.agents import VerifierAgent

    return {
        "retrieve": lambda q, s, c: [],
        "generate": lambda q, s, c: "答案【出处：《公告》】",
        "verify": VerifierAgent(lambda q, s, c: Verdict(ok=True)).run,
    }


class ServeSessionWiringTest(unittest.TestCase):
    def setUp(self):
        serve._SESSIONS.clear()
        self.addCleanup(serve._SESSIONS.clear)

    def _ask(self, question, session_id, user=USER_A):
        from ragbot.flow import answer as real_answer
        import ragbot.llm  # noqa: F401  先导入，干净环境里 patch 才能找到模块属性

        captured = []

        def fake_answer(q, **kwargs):
            kwargs.setdefault("handlers", _handlers())
            result = real_answer(q, **kwargs)
            captured.append(result)
            return result

        payload = {"question": question, "auto_task": False}
        if session_id:
            payload["session_id"] = session_id
        with patch("design_crane.serve._user_api_key", return_value="test-key"), \
                patch("ragbot.flow.answer", side_effect=fake_answer), \
                patch("ragbot.llm.chat_once", side_effect=AssertionError("不该调用模型")):
            serve._ask(payload, user)
        return captured[-1]

    def test_follow_up_inherits_previous_turn(self):
        self._ask("上海2026年报名时间是什么", "s-1")
        second = self._ask("那广东呢", "s-1")
        target = second["slots"]["targets"][0]
        self.assertEqual(target["region"], "广东")
        self.assertEqual(target["year"], 2026, "年度要沿用上一轮")
        self.assertEqual(second["slots"]["field"], "报名时间", "事项要沿用上一轮")

    def test_other_session_does_not_inherit(self):
        self._ask("上海2026年报名时间是什么", "s-1")
        other = self._ask("那广东呢", "s-2")
        self.assertIsNone(other["slots"]["targets"][0]["year"])
        self.assertEqual(other["slots"]["field"], "")

    def test_other_user_does_not_inherit(self):
        self._ask("上海2026年报名时间是什么", "s-1", USER_A)
        other = self._ask("那广东呢", "s-1", USER_B)
        self.assertIsNone(other["slots"]["targets"][0]["year"])

    def test_without_session_id_stays_single_turn(self):
        result = self._ask("那广东呢", "")
        self.assertIsNone(result["slots"]["targets"][0]["year"])
        self.assertEqual(result["slots"]["field"], "")


if __name__ == "__main__":
    unittest.main()
