import unittest
from unittest.mock import AsyncMock

from src.client import InvoiceShelfClient


class ExpensePatchTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.client = InvoiceShelfClient("https://example.invalid")
        self.original = dict(expense_date="2026-02-01", amount=12345, currency_id=2,
                             expense_category_id=4, exchange_rate="1.25", taxes=[])
        self.client.request = AsyncMock(return_value={"data": self.original})
        self.client.put = AsyncMock(return_value={"data": self.original})
        self.client._bootstrap_seeded = True
        self.client._currencies_by_id = {2: {"precision": 2}}

    async def test_preserves_minor_units_and_required_fields(self):
        await self.client.update_expense(1, {"notes": "edited"}, "test")
        sent = self.client.put.await_args.kwargs["json"]
        self.assertEqual(sent, {k: v for k, v in self.original.items() if k != "taxes"} | {"notes": "edited"})
        self.assertFalse(self.client.request.await_args.kwargs["convert_money"])

    async def test_currency_change_requires_amount_and_rate(self):
        with self.assertRaises(ValueError):
            await self.client.update_expense(1, {"currency_id": 3}, "test")
        self.client.put.assert_not_awaited()

    async def test_mcp_notes_edit_does_not_inject_company_defaults(self):
        from unittest.mock import patch

        from fastmcp import Client
        from src import main

        token = main._current_user_token.set("test")
        self.addCleanup(main._current_user_token.reset, token)
        self.client._company_currency_id = 1
        with patch.object(main, "_client", self.client):
            async with Client(main.mcp) as mcp:
                await mcp.call_tool("update_expense", {"id": 1, "notes": "edited"})
        sent = self.client.put.await_args.kwargs["json"]
        self.assertEqual((sent["amount"], sent["currency_id"], sent["exchange_rate"]), (12345, 2, "1.25"))
