# -*- coding: utf-8 -*-
"""Тесты улучшений 1.6 beta: прибыль, история покупателей, Telegram-кнопки."""
import os
import sys
import tempfile
import unittest

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

from core.importer import (
    export_csv, parse_csv_records_with_lot, parse_csv_records_with_lot_cost,
)
from core.notifications import TelegramNotifier
from core.settings import Settings
from core.storage import (
    AccountStorage, ORDER_DELIVERED, ORDER_REFUNDED,
)


class StorageProfitAndHistoryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.storage = AccountStorage(os.path.join(self.tmp.name, "accounts.db"))

    def tearDown(self):
        self.storage.close()
        self.tmp.cleanup()

    def test_purchase_cost_and_profit(self):
        acc_id = self.storage.add("500", "u1", "p1", purchase_cost=40)
        self.assertEqual(self.storage.get_account(acc_id)["purchase_cost"], 40.0)
        self.storage.upsert_order(
            "S1", status=ORDER_DELIVERED, order_kind="sale", price=100.0,
            account_id=acc_id, account_login="u1", buyer="Buyer", lot_key="500",
            chat_id="777",
        )
        self.storage.upsert_order(
            "R1", status=ORDER_DELIVERED, order_kind="rent", price=30.0,
            buyer="Buyer", lot_key="500", chat_id="777",
        )
        stats = self.storage.stats()
        self.assertEqual(stats["total_revenue"], 130.0)
        self.assertEqual(stats["total_cost"], 40.0)
        self.assertEqual(stats["total_profit"], 90.0)
        self.assertEqual(stats["today_cost"], 40.0)
        self.assertEqual(stats["today_profit"], 90.0)
        lot = stats["by_lot"][0]
        self.assertEqual(lot["cost"], 40.0)
        self.assertEqual(lot["profit"], 90.0)

        self.storage.update_account(acc_id, purchase_cost=55)
        self.assertEqual(self.storage.get_account(acc_id)["purchase_cost"], 55.0)

    def test_csv_purchase_cost_roundtrip(self):
        items = [{
            "lot_key": "500", "login": "u1", "password": "p1", "steam_guard": "s1",
            "email": "e@x.ru", "email_password": "ep", "backup_codes": "codes",
            "region": "RU", "purchase_cost": 42.5, "note": "n", "status": "свободен",
        }]
        text = export_csv(items)
        self.assertIn("purchase_cost", text.splitlines()[0])
        records, lot = parse_csv_records_with_lot_cost(text)
        self.assertEqual(lot, "500")
        self.assertEqual(len(records[0]), 8)
        self.assertEqual(records[0][7], "42.5")
        legacy_records, _ = parse_csv_records_with_lot(text)
        self.assertEqual(len(legacy_records[0]), 7)
        added, skipped = self.storage.add_many_unique("500", records)
        self.assertEqual((added, skipped), (1, 0))
        self.assertEqual(self.storage.all()[0]["purchase_cost"], 42.5)

    def test_buyer_history_and_latest_order_for_chat(self):
        self.storage.upsert_order(
            "S1", status=ORDER_DELIVERED, order_kind="sale", price=100.0,
            buyer="Buyer", chat_id="777",
        )
        self.storage.upsert_order(
            "S2", status=ORDER_REFUNDED, order_kind="sale", price=50.0,
            buyer="Buyer", chat_id="777",
        )
        history = self.storage.buyer_history("buyer")
        self.assertEqual(history, {"total": 2, "delivered": 1, "refunds": 1, "errors": 0})
        latest = self.storage.latest_order_for_chat("777", "Buyer")
        self.assertIsNotNone(latest)
        self.assertIn(latest["order_id"], ("S1", "S2"))
        self.assertIsNotNone(self.storage.latest_order_for_chat(777, "nobody"))
        self.assertIsNone(self.storage.latest_order_for_chat("888", "nobody"))


class TelegramButtonsTests(unittest.TestCase):
    def test_send_buttons_and_callback_query(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = Settings(os.path.join(tmp, "config.json"))
            settings.data.update({
                "telegram_enabled": True, "telegram_token": "token",
                "telegram_chat_id": "42",
            })

            class Log:
                def error(self, message):
                    pass
                def info(self, message):
                    pass
                def warn(self, message):
                    pass

            class FakeTelegram(TelegramNotifier):
                def __init__(self, s, l):
                    super().__init__(s, l)
                    self.updates = [
                        {"update_id": 10, "callback_query": {
                            "id": "cb1", "data": "/stock",
                            "message": {"chat": {"id": 42}},
                        }},
                        {"update_id": 11, "callback_query": {
                            "id": "cb2", "data": "/status",
                            "message": {"chat": {"id": 99}},
                        }},
                    ]
                    self.sent = []
                    self.answered = []

                def _request(self, method, payload):
                    if method == "getUpdates":
                        result, self.updates = self.updates, []
                        return {"ok": True, "result": result}
                    if method == "sendMessage":
                        self.sent.append(payload)
                        return {"ok": True}
                    if method == "answerCallbackQuery":
                        self.answered.append(payload)
                        return {"ok": True}
                    return {"ok": False}

            notifier = FakeTelegram(settings, Log())
            notifier.poll_commands(
                lambda text: {"text": "Ответ " + text,
                              "buttons": [[("Статус", "/status"), ("Остатки", "/stock")]]})
            self.assertEqual(len(notifier.sent), 1)
            self.assertEqual(notifier.sent[0]["text"], "Ответ /stock")
            self.assertIn("reply_markup", notifier.sent[0])
            self.assertIn("inline_keyboard", notifier.sent[0]["reply_markup"])
            self.assertEqual(notifier.answered[0]["callback_query_id"], "cb1")
            self.assertEqual(notifier._offset, 12)


if __name__ == "__main__":
    unittest.main()
