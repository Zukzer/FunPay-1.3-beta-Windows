# -*- coding: utf-8 -*-
"""Тесты обхода устаревшего lot_id в FunPayAPI.get_balance()."""
import os
import sys
import unittest
from types import SimpleNamespace

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

from core import withdrawal


def make_balance(rub=100.0):
    return SimpleNamespace(total_rub=rub, available_rub=rub, total_usd=0.0,
                           available_usd=0.0, total_eur=0.0, available_eur=0.0)


class FakeAccount:
    def __init__(self, valid_lot_id, profile_lots=None, public_lots=None):
        self.id = 12345
        self.valid_lot_id = valid_lot_id
        self.profile_lots = profile_lots or []
        self.public_lots = public_lots or []
        self.balance_calls = []
        self.public_calls = []

    def get_balance(self, lot_id=18853876):
        self.balance_calls.append(lot_id)
        if lot_id == self.valid_lot_id:
            return make_balance()
        raise RuntimeError("Request failed. Status code: 404")

    def get_user(self, user_id):
        return SimpleNamespace(get_lots=lambda: list(self.profile_lots))

    def get_sorted_subcategories(self):
        return {"common": {42: object()}}

    def get_subcategory_public_lots(self, subcategory_type, subcategory_id):
        self.public_calls.append((subcategory_type, subcategory_id))
        return list(self.public_lots)


class BalanceFallbackTests(unittest.TestCase):
    def test_preferred_lot_id_used_first(self):
        account = FakeAccount(valid_lot_id=999)
        balance, lot_id = withdrawal.get_balance_with_fallback(
            account, preferred_lot_id=999)
        self.assertEqual(lot_id, 999)
        self.assertEqual(account.balance_calls, [999])
        self.assertEqual(balance.available_rub, 100.0)

    def test_profile_lots_used_when_preferred_missing(self):
        account = FakeAccount(valid_lot_id=555, profile_lots=[SimpleNamespace(id="555")])
        balance, lot_id = withdrawal.get_balance_with_fallback(
            account, preferred_lot_id=18853876)
        self.assertEqual(lot_id, 555)
        self.assertEqual(account.balance_calls, [18853876, 555])
        self.assertEqual(balance.total_rub, 100.0)

    def test_public_lots_used_when_profile_has_no_lots(self):
        account = FakeAccount(valid_lot_id=777, public_lots=[SimpleNamespace(id=777)])
        balance, lot_id = withdrawal.get_balance_with_fallback(account)
        self.assertEqual(lot_id, 777)
        self.assertEqual(account.public_calls, [("common", 42)])
        self.assertEqual(balance.total_rub, 100.0)

    def test_all_lots_fail_with_404_message(self):
        account = FakeAccount(valid_lot_id=-1,
                              profile_lots=[SimpleNamespace(id="555")])
        with self.assertRaises(RuntimeError) as ctx:
            withdrawal.get_balance_with_fallback(account)
        self.assertIn("404", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
