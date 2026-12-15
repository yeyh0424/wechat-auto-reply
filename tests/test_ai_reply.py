"""Offline tests for the optional AI reply path."""
from __future__ import annotations

import unittest

import ai_reply
from ai_reply import (AIConnectionError, AIError, build_messages, clean_reply,
                      generate_reply, start_local_service)
from reply_core import AllFriendsSession, Message, ReplySession, Settings
from dataclasses import replace
from threading import Event


def fake_post(returned, calls=None):
    def post(url, payload, api_key, timeout):
        if calls is not None:
            calls.append((url, payload, api_key, timeout))
        if isinstance(returned, Exception):
            raise returned
        return returned
    return post


def ok(text):
    return {"choices": [{"message": {"content": text}}]}


def ai_settings(**overrides):
    values = dict(
        ai_enabled=True, ai_api_key="k", ai_model="m",
        ai_base_url="https://example.test/v1", ai_max_chars=40,
        preview_only=False,
    )
    values.update(overrides)
    return Settings(**values)


class CleanReplyTests(unittest.TestCase):
    def test_strips_quotes_and_whitespace(self):
        self.assertEqual(clean_reply('  「哈哈好的」  '), "哈哈好的")
        self.assertEqual(clean_reply('"行吧"'), "行吧")

    def test_collapses_inner_whitespace(self):
        self.assertEqual(clean_reply("晚点  聊"), "晚点 聊")

    def test_clamps_long_text(self):
        self.assertEqual(clean_reply("一二三四五六七八九十", 5), "一二三四五")

    def test_prefers_break_character(self):
        self.assertEqual(clean_reply("好的，那明天见吧朋友", 8), "好的，")

    def test_ignores_short_break(self):
        # A break near the very start should not truncate to almost nothing.
        self.assertEqual(clean_reply("，一二三四五六七八九十", 6), "，一二三四五")


class BuildMessagesTests(unittest.TestCase):
    def test_includes_system_and_user(self):
        messages = build_messages("人設", "在嗎", [], 40)
        self.assertEqual(messages[0]["role"], "system")
        self.assertIn("人設", messages[0]["content"])
        self.assertIn("40", messages[0]["content"])
        self.assertEqual(messages[-1], {"role": "user", "content": "在嗎"})

    def test_history_maps_to_alternating_roles(self):
        messages = build_messages("", "第二句", [(True, "第一句"), (False, "回一")], 40)
        self.assertEqual([m["role"] for m in messages],
                         ["system", "user", "assistant", "user"])
        self.assertEqual(messages[1]["content"], "第一句")

    def test_blank_history_entries_are_dropped(self):
        messages = build_messages("", "hi", [(True, ""), (False, "  "), (True, "x")], 40)
        self.assertEqual([m["role"] for m in messages], ["system", "user", "user"])
        self.assertEqual(messages[1]["content"], "x")

    def test_history_text_is_clamped(self):
        messages = build_messages("", "hi", [(True, "長" * 2000)], 40)
        self.assertEqual(len(messages[1]["content"]), 500)


class GenerateReplyTests(unittest.TestCase):
    def test_posts_to_chat_completions(self):
        calls = []
        reply = generate_reply(
            base_url="https://example.test/v1/", api_key=" k ", model="m",
            message="在嗎", post=fake_post(ok("在的"), calls))
        self.assertEqual(reply, "在的")
        url, payload, key, timeout = calls[0]
        self.assertEqual(url, "https://example.test/v1/chat/completions")
        self.assertEqual(key, "k")
        self.assertEqual(payload["model"], "m")
        self.assertFalse(payload["stream"])

    def test_requires_api_key(self):
        with self.assertRaises(AIError):
            generate_reply(base_url="https://x/v1", api_key="  ", model="m",
                           message="hi", post=fake_post(ok("a")))

    def test_local_service_needs_no_api_key(self):
        reply = generate_reply(base_url="http://127.0.0.1:11434/v1", api_key="",
                               model="m", message="hi", post=fake_post(ok("a")))
        self.assertEqual(reply, "a")

    def test_localhost_without_port_needs_no_api_key(self):
        reply = generate_reply(base_url="http://localhost/v1", api_key="",
                               model="m", message="hi", post=fake_post(ok("a")))
        self.assertEqual(reply, "a")

    def test_remote_service_still_requires_key(self):
        with self.assertRaises(AIError):
            generate_reply(base_url="http://192.168.1.9:11434/v1", api_key="",
                           model="m", message="hi", post=fake_post(ok("a")))

    def test_thinking_disabled_in_payload(self):
        calls = []
        generate_reply(base_url="http://127.0.0.1:11434/v1", api_key="", model="m",
                       message="hi", post=fake_post(ok("a"), calls))
        # 實測本機 Ollama：只有 reasoning_effort 真的會關閉思考，
        # chat_template_kwargs 會被忽略（模型仍把 token 全花在思考）。
        self.assertEqual(calls[0][1]["reasoning_effort"], "none")

    def test_empty_key_omits_authorization_header(self):
        sent = {}

        def capture(url, payload, api_key, timeout):
            sent["key"] = api_key
            return ok("a")
        generate_reply(base_url="http://127.0.0.1:11434/v1", api_key="", model="m",
                       message="hi", post=capture)
        self.assertEqual(sent["key"], "")

    def test_requires_model(self):
        with self.assertRaises(AIError):
            generate_reply(base_url="https://x/v1", api_key="k", model="",
                           message="hi", post=fake_post(ok("a")))

    def test_rejects_bad_base_url(self):
        with self.assertRaises(AIError):
            generate_reply(base_url="ftp://x", api_key="k", model="m",
                           message="hi", post=fake_post(ok("a")))

    def test_rejects_malformed_response(self):
        with self.assertRaises(AIError):
            generate_reply(base_url="https://x/v1", api_key="k", model="m",
                           message="hi", post=fake_post({"nope": 1}))

    def test_rejects_empty_reply_after_retry(self):
        calls = []
        with self.assertRaises(AIError):
            generate_reply(base_url="https://x/v1", api_key="k", model="m",
                           message="hi", post=fake_post(ok("   "), calls))
        self.assertEqual(len(calls), 2, "空回覆應重試一次才失敗")

    def test_retry_recovers_from_empty_reply(self):
        responses = [ok(""), ok("有回覆了")]
        calls = []

        def post(url, payload, api_key, timeout):
            calls.append(1)
            return responses[len(calls) - 1]
        reply = generate_reply(base_url="https://x/v1", api_key="k", model="m",
                               message="hi", post=post)
        self.assertEqual(reply, "有回覆了")
        self.assertEqual(len(calls), 2)

    def test_clamps_reply(self):
        reply = generate_reply(base_url="https://x/v1", api_key="k", model="m",
                               message="hi", max_chars=3, post=fake_post(ok("一二三四五")))
        self.assertEqual(reply, "一二三")


class LocalServiceStartTests(unittest.TestCase):
    """Ollama 沒在跑時應該自己拉起來，但只在真正的 Ollama 端點上動手。"""

    def setUp(self):
        ai_reply._last_start_attempt = 0.0
        self._saved = (ai_reply._find_ollama_exe, ai_reply._spawn,
                       ai_reply._port_open)

    def tearDown(self):
        (ai_reply._find_ollama_exe, ai_reply._spawn,
         ai_reply._port_open) = self._saved

    def patch(self, exe, spawn, port_open):
        ai_reply._find_ollama_exe = lambda: exe
        ai_reply._spawn = spawn
        ai_reply._port_open = port_open

    def test_ignores_remote_host(self):
        self.assertFalse(start_local_service("https://api.deepseek.com/v1"))

    def test_ignores_other_local_port(self):
        # LM Studio 之類的其他本機服務：開 Ollama 幫不上忙。
        self.assertFalse(start_local_service("http://127.0.0.1:1234/v1"))

    def test_returns_false_without_executable(self):
        spawned = []
        self.patch(None, spawned.append, lambda host, port: True)
        self.assertFalse(start_local_service("http://127.0.0.1:11434/v1"))
        self.assertEqual(spawned, [])

    def test_spawns_and_waits_for_the_port(self):
        spawned = []
        self.patch(r"C:\fake\ollama.exe", spawned.append, lambda host, port: True)
        self.assertTrue(start_local_service("http://127.0.0.1:11434/v1"))
        self.assertEqual(spawned, [r"C:\fake\ollama.exe"])

    def test_reports_failure_when_the_port_never_opens(self):
        spawned = []
        self.patch(r"C:\fake\ollama.exe", spawned.append, lambda host, port: False)
        self.assertFalse(start_local_service("http://127.0.0.1:11434/v1", wait=0))
        self.assertEqual(len(spawned), 1)

    def test_cooldown_blocks_a_second_spawn(self):
        spawned = []
        self.patch(r"C:\fake\ollama.exe", spawned.append, lambda host, port: True)
        self.assertTrue(start_local_service("http://127.0.0.1:11434/v1"))
        self.assertFalse(start_local_service("http://127.0.0.1:11434/v1"))
        self.assertEqual(len(spawned), 1)


class ConnectionRecoveryTests(unittest.TestCase):
    def test_local_refusal_starts_service_and_retries(self):
        calls, started = [], []

        def post(url, payload, key, timeout):
            calls.append(url)
            if len(calls) == 1:
                raise AIConnectionError("無法連線到 AI 服務：拒絕連線")
            return ok("在啦")

        reply = generate_reply(
            base_url="http://127.0.0.1:11434/v1", api_key="", model="m",
            message="hi", post=post,
            start_service=lambda url: started.append(url) or True)
        self.assertEqual(reply, "在啦")
        self.assertEqual(len(calls), 2)
        self.assertEqual(started, ["http://127.0.0.1:11434/v1"])

    def test_remote_refusal_never_starts_service(self):
        started = []

        def post(*args):
            raise AIConnectionError("拒絕連線")

        with self.assertRaises(AIConnectionError):
            generate_reply(base_url="https://x/v1", api_key="k", model="m",
                           message="hi", post=post,
                           start_service=lambda url: started.append(url) or True)
        self.assertEqual(started, [])

    def test_failed_start_keeps_the_connection_error(self):
        def post(*args):
            raise AIConnectionError("拒絕連線")

        with self.assertRaises(AIConnectionError):
            generate_reply(base_url="http://127.0.0.1:11434/v1", api_key="",
                           model="m", message="hi", post=post,
                           start_service=lambda url: False)

    def test_retry_budget_is_shared_with_the_empty_retry(self):
        # 拉起服務後只剩一次機會；拿到空回覆就照原本的規則失敗。
        responses = [AIConnectionError("拒絕連線"), ok("")]

        def post(*args):
            item = responses.pop(0)
            if isinstance(item, Exception):
                raise item
            return item

        with self.assertRaises(AIError):
            generate_reply(base_url="http://127.0.0.1:11434/v1", api_key="",
                           model="m", message="hi", post=post,
                           start_service=lambda url: True)


class SessionAITests(unittest.TestCase):
    def run_message(self, settings, text, ai=None, kind="text"):
        log = []
        stop = Event()
        backend = type("B", (), {
            "is_incoming": lambda self, m: True,
            "send": lambda self, t, s: log.append(("sent", t)) or True,
        })()
        settings = replace(settings, contact="好友")
        session = ReplySession(settings, log.append, ai=ai)
        session.tracker.initialized, session.tracker.previous = True, [(1,)]
        session.handle_message(backend, Message((2,), kind, text), stop)
        return log

    def test_rule_wins_over_ai(self):
        ai_called = []
        log = self.run_message(ai_settings(), "有急事找你",
                               ai=lambda *a: ai_called.append(1) or "ai回覆")
        self.assertEqual(ai_called, [])
        self.assertTrue(any("打電話" in str(x) for x in log))

    def test_ai_used_when_no_rule_matches(self):
        log = self.run_message(ai_settings(), "今天天氣真好", ai=lambda s, m, h: "是呀")
        self.assertIn(("sent", "[自動回覆] 是呀"), log)

    def test_ai_failure_falls_back_to_default(self):
        def boom(*a):
            raise AIError("斷線")
        log = self.run_message(ai_settings(), "隨便聊聊", ai=boom)
        self.assertTrue(any("AI 回覆失敗" in str(x) for x in log))
        self.assertTrue(any(s[0] == "sent" and "稍後會聯絡你" in s[1] for s in log))

    def test_voice_never_calls_ai(self):
        ai_called = []
        log = self.run_message(ai_settings(), "[語音訊息]", kind="voice",
                               ai=lambda *a: ai_called.append(1) or "ai")
        self.assertEqual(ai_called, [])
        self.assertTrue(any(s[0] == "sent" and "稍後會聯絡你" in s[1] for s in log))

    def test_ai_disabled_uses_default(self):
        log = self.run_message(replace(Settings(), preview_only=False), "隨便聊聊", ai=lambda *a: "ai")
        self.assertTrue(any(s[0] == "sent" and "稍後會聯絡你" in s[1] for s in log))

    def test_preview_does_not_send(self):
        settings = replace(ai_settings(), preview_only=True)
        log = self.run_message(settings, "隨便聊聊", ai=lambda *a: "哈")
        self.assertFalse(any(s[0] == "sent" for s in log))
        self.assertTrue(any("預覽回覆" in str(x) for x in log))

    def test_history_records_incoming_once_and_outgoing(self):
        history = []
        log = []
        backend = type("B", (), {
            "is_incoming": lambda self, m: True,
            "send": lambda self, t, s: True,
        })()
        session = ReplySession(replace(ai_settings(), contact="好友"), log.append,
                               ai=lambda s, m, h: "好的", history=history)
        session.handle_message(backend, Message((2,), "text", "在嗎"), Event())
        self.assertEqual(history, [(True, "在嗎"), (False, "[自動回覆] 好的")])

    def test_current_message_not_duplicated_in_context(self):
        # The line under reply is passed as `message`; it must not also appear
        # in the history handed to the AI.
        seen = []
        history = []
        session = ReplySession(replace(ai_settings(), contact="好友"), lambda m: None,
                               ai=lambda s, m, h: seen.append((m, list(h))) or "好", history=history)
        backend = type("B", (), {"is_incoming": lambda self, m: True,
                                 "send": lambda self, t, s: True})()
        session.handle_message(backend, Message((2,), "text", "第一句"), Event())
        message, context = seen[0]
        self.assertEqual(message, "第一句")
        self.assertEqual(context, [])

    def test_repeat_message_not_appended_twice(self):
        history = []
        session = ReplySession(replace(ai_settings(), contact="好友"), lambda m: None,
                               ai=lambda s, m, h: "好", history=history)
        backend = type("B", (), {"is_incoming": lambda self, m: True,
                                 "send": lambda self, t, s: False})()
        # Two retries of the same line: only the first may enter the context.
        session.handle_message(backend, Message((2,), "text", "同一句"), Event())
        session.handle_message(backend, Message((2,), "text", "同一句"), Event())
        self.assertEqual([h for h in history if h[0] is True], [(True, "同一句")])


class ValidationTests(unittest.TestCase):
    def test_ai_enabled_requires_key(self):
        with self.assertRaises(ValueError):
            Settings(ai_enabled=True, ai_base_url="https://api.example.com/v1",
                     ai_api_key="").validate(require_contact=False)

    def test_local_endpoint_needs_no_key(self):
        Settings(ai_enabled=True, ai_base_url="http://127.0.0.1:11434/v1",
                 ai_api_key="").validate(require_contact=False)

    def test_localhost_needs_no_key(self):
        Settings(ai_enabled=True, ai_base_url="http://localhost:11434/v1",
                 ai_api_key="").validate(require_contact=False)

    def test_ai_enabled_requires_model(self):
        with self.assertRaises(ValueError):
            Settings(ai_enabled=True, ai_api_key="k", ai_model=" ").validate(require_contact=False)

    def test_ai_enabled_requires_url(self):
        with self.assertRaises(ValueError):
            Settings(ai_enabled=True, ai_api_key="k", ai_model="m",
                     ai_base_url="example.com").validate(require_contact=False)

    def test_ai_disabled_needs_nothing(self):
        Settings(ai_enabled=False, ai_api_key="").validate(require_contact=False)

    def test_max_chars_bounds(self):
        for bad in (0, 501, True, "40"):
            with self.assertRaises(ValueError):
                Settings(ai_max_chars=bad).validate(require_contact=False)

    def test_timeout_bounds(self):
        for bad in (2, 121, True):
            with self.assertRaises(ValueError):
                Settings(ai_timeout=bad).validate(require_contact=False)


if __name__ == "__main__":
    unittest.main()
