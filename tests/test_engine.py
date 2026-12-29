# -*- coding: utf-8 -*-
"""Тесты движка с моками FunPayAPI."""
import os
import sys
import tempfile
import time
import unittest
from types import SimpleNamespace

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

from core.engine import FunPayEngine, format_delivery
from core.settings import Settings
from core.storage import AccountStorage, STATUS_FREE, STATUS_SOLD


class FakeLog:
    def __init__(self):
        self.messages = []

    def info(self, m):
        self.messages.append(("info", m))

    def warn(self, m):
        self.messages.append(("warn", m))

    def error(self, m):
        self.messages.append(("error", m))

    def texts(self):
        return "\n".join(m for _, m in self.messages)


class FakeAcc:
    """Мок аккаунта FunPayAPI."""

    def __init__(self, username="Seller", categories=None, raise_error=False, send_error=False):
        self.username = username
        self.categories = categories if categories is not None else {1: SimpleNamespace(id=1)}
        self.raise_error = raise_error
        self.send_error = send_error
        self.sent = []
        self.raised = []
        self.chats = {"Buyer": SimpleNamespace(id=555)}

    def send_message(self, chat_id, text=None, chat_name=None, **kwargs):
        if self.send_error:
            raise ConnectionError("нет сети")
        self.sent.append((chat_id, text, chat_name))
        return SimpleNamespace(id=1)

    def get_chat_by_name(self, name, make_request=False):
        return self.chats.get(name)

    def raise_lots(self, category_id, *args, **kwargs):
        if self.raise_error:
            raise RuntimeError("поднятие недоступно")
        self.raised.append(category_id)
        return True


class EngineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.settings = Settings(os.path.join(self.tmp.name, "config.json"))
        self.storage = AccountStorage(os.path.join(self.tmp.name, "accounts.db"))
        self.log = FakeLog()
        self.acc = FakeAcc()
        self.engine = FunPayEngine(self.settings, self.storage, self.log,
                                   api_factory=lambda token: self.acc)

    def tearDown(self):
        self.engine.stop()
        self.storage.close()
        self.tmp.cleanup()

    def _order(self, order_id="1", description="", lot_id=None, chat_id=777, buyer="Buyer"):
        return SimpleNamespace(id=order_id, description=description, lot_id=lot_id,
                               chat_id=chat_id, buyer_username=buyer, subcategory_name="")

    def _msg(self, text="Привет", author="Buyer", chat_id=777, by_bot=False):
        return SimpleNamespace(text=text, author=author, chat_id=chat_id, by_bot=by_bot)

    def test_order_delivers_account_and_marks_sold(self):
        self.storage.add("12345", "buyer_login", "buyer_pass", "cnOgv/KdpLoP6Nbh0GMkXkPXALQ=")
        self.engine._handle_new_order(self.acc, self._order(description="Покупка лота 12345"))
        self.assertEqual(len(self.acc.sent), 1)
        chat_id, text, _ = self.acc.sent[0]
        self.assertEqual(chat_id, 777)
        self.assertIn("buyer_login", text)
        self.assertIn("buyer_pass", text)
        code = text.split("Код Steam Guard: ")[1].split()[0]
        self.assertEqual(len(code), 5)
        self.assertEqual(self.storage.all()[0]["status"], STATUS_SOLD)

    def test_order_by_lot_id(self):
        self.storage.add("777001", "l1", "p1")
        self.storage.add("777002", "l2", "p2")
        self.engine._handle_new_order(self.acc, self._order(description="непонятное описание", lot_id="777002"))
        self.assertIn("l2", self.acc.sent[0][1])
        statuses = {a["login"]: a["status"] for a in self.storage.all()}
        self.assertEqual(statuses["l1"], STATUS_FREE)
        self.assertEqual(statuses["l2"], STATUS_SOLD)

    def test_order_no_free_sends_sold_out(self):
        self.settings.data["sold_out_text"] = "Товар закончился, ожидайте"
        self.engine._handle_new_order(self.acc, self._order(description="лот 999"))
        self.assertEqual(len(self.acc.sent), 1)
        self.assertEqual(self.acc.sent[0][1], "Товар закончился, ожидайте")
        self.assertIn("свободный аккаунт не найден", self.log.texts())

    def test_order_chat_by_buyer_name_when_no_chat_id(self):
        self.storage.add("55", "login55", "pass55")
        self.engine._handle_new_order(self.acc, self._order(description="лот 55", chat_id=None))
        self.assertEqual(self.acc.sent[0][0], 555)

    def test_order_send_failure_keeps_account_free(self):
        self.storage.add("55", "login55", "pass55")
        self.acc.send_error = True
        self.engine._handle_new_order(self.acc, self._order(description="лот 55"))
        self.assertEqual(self.storage.all()[0]["status"], STATUS_FREE)
        self.assertIn("не удалось отправить", self.log.texts())

    def test_auto_reply_once_per_chat(self):
        self.settings.data["auto_reply"] = True
        self.settings.data["auto_reply_text"] = "Здравствуйте!"
        self.engine._handle_new_message(self.acc, self._msg(chat_id=10))
        self.engine._handle_new_message(self.acc, self._msg(chat_id=10))
        self.engine._handle_new_message(self.acc, self._msg(chat_id=11))
        self.assertEqual(len(self.acc.sent), 2)
        self.assertEqual(self.acc.sent[0][1], "Здравствуйте!")

    def test_auto_reply_skips_own_messages_and_disabled(self):
        self.settings.data["auto_reply"] = True
        self.engine._handle_new_message(self.acc, self._msg(author="Seller", chat_id=1))
        self.acc_sent = self.acc.sent
        self.assertEqual(self.acc.sent, [])
        self.settings.data["auto_reply"] = False
        self.engine._handle_new_message(self.acc, self._msg(author="Buyer", chat_id=2))
        self.assertEqual(self.acc.sent, [])

    def test_auto_raise_calls_and_handles_errors(self):
        self.settings.data["auto_raise"] = True
        self.settings.data["raise_interval_minutes"] = 60
        self.engine.raise_all_lots(self.acc)
        self.assertEqual(self.acc.raised, [1])
        self.acc.raise_error = True
        self.engine.raise_all_lots(self.acc)
        self.assertIn("Автоподнятие: ошибка", self.log.texts())

    def test_raise_rate_limit(self):
        self.settings.data["auto_raise"] = True
        self.settings.data["raise_interval_minutes"] = 60
        self.engine._try_raise(self.acc)
        self.engine._try_raise(self.acc)
        self.assertEqual(self.acc.raised, [1])

    def test_engine_run_with_mock_runner(self):
        self.settings.data["golden_key"] = "test-key"
        self.storage.add("100", "run_login", "run_pass")
        events = [
            SimpleNamespace(type=SimpleNamespace(name="NEW_ORDER"), order=self._order(description="лот 100")),
            SimpleNamespace(type=SimpleNamespace(name="NEW_MESSAGE"), message=self._msg(author="Buyer", chat_id=888)),
            SimpleNamespace(type=SimpleNamespace(name="ORDER_STATUS_CHANGED")),
        ]
        engine = self.engine
        engine.settings.data["auto_reply"] = True
        engine.settings.data["auto_reply_text"] = "Автоответ"

        class FakeRunner:
            def listen(self, requests_delay=4):
                for ev in events:
                    yield ev
                engine.stop()

        self.acc.runner = FakeRunner()
        engine.start()
        engine.join(timeout=5)
        self.assertFalse(engine.running)
        texts = [t for _, t, _ in self.acc.sent]
        self.assertTrue(any("run_login" in t for t in texts), texts)
        self.assertIn("Автоответ", texts)
        self.assertEqual(len([t for t in texts if t == "Автоответ"]), 1)
        self.assertIn("Движок запущен", self.log.texts())
        self.assertIn("Движок остановлен", self.log.texts())

    def test_start_without_key_does_not_crash(self):
        self.settings.data["golden_key"] = ""
        self.engine.start()
        self.assertFalse(self.engine.running)
        self.assertIn("Не указан золотой ключ", self.log.texts())

    def test_bad_token_init_logs_error(self):
        self.settings.data["golden_key"] = "bad-key"

        def factory(token):
            raise ValueError("неверный золотой ключ")

        engine = FunPayEngine(self.settings, self.storage, self.log, api_factory=factory)
        engine.start()
        engine.join(timeout=5)
        self.assertFalse(engine.running)
        self.assertIn("Не удалось подключиться", self.log.texts())

    def test_format_delivery(self):
        out = format_delivery("L:{login} P:{password} G:{steam_guard} {unknown}", "u", "p", "ABCDE")
        self.assertEqual(out, "L:u P:p G:ABCDE {unknown}")


if __name__ == "__main__":
    unittest.main()
