import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import requests
from core import xoxno_risk_alerts as risk

KEY = "XLEND-18dc6f-01"
KEY2 = "XLEND-18dc6f-02"
WALLET = "erd17xy74ymvw8qupgh3e2pg2y7dp3fxsd0vl6et309yh0t7evz28l5s24y7f5"

def encode(n):
    raw = n.to_bytes((n.bit_length()+7)//8,"big")
    return [len(raw).to_bytes(4,"big") + raw + b"\x00\x00\x00\x1b"]

class Detector(unittest.TestCase):
    def test_exact_boundaries(self):
        for hf in (risk.ONE, risk.ONE+1, risk.NEAR):
            self.assertEqual(risk.decision(None,(hf,False)),("near","near"))
        self.assertEqual(risk.decision(None,(risk.NEAR+1,False)),(None,None))

    def test_no_repeat_and_separate_escalation(self):
        self.assertEqual(risk.decision("near",(risk.ONE,False)),("near",None))
        self.assertEqual(risk.decision("near",(risk.ONE-1,True)),("eligible","eligible"))
        self.assertEqual(risk.decision("eligible",(risk.ONE-1,True)),("eligible",None))
        self.assertEqual(risk.decision(None,(risk.ONE-1,True)),(None,None))

    def test_rearm_and_unknown_dont_reset(self):
        self.assertEqual(risk.decision("near",None),("near",None))
        self.assertEqual(risk.decision("near",(risk.ONE-1,False)),("near",None))
        self.assertEqual(risk.decision("near",(risk.RESET-1,False)),("near",None))
        self.assertEqual(risk.decision("near",(risk.RESET,False)),(None,None))

    def test_protocol_scale_and_contradiction(self):
        vm = Mock()
        vm.query.side_effect = [[b""],encode(risk.ONE+1)]
        self.assertEqual(risk.read_position(KEY,vm=vm),(risk.ONE+1,False))
        vm.query.side_effect = [[b"\x01"],encode(risk.ONE)]
        self.assertIsNone(risk.read_position(KEY,vm=vm))
        vm.query.side_effect = [[b""],[b"invalid"]]
        self.assertIsNone(risk.read_position(KEY,vm=vm))
        vm.query.side_effect = requests.ReadTimeout
        self.assertIsNone(risk.read_position(KEY,vm=vm))

    def test_stale(self):
        vm = Mock()
        vm.query.side_effect = [[b""],encode(risk.ONE+1)]
        with patch.object(risk.time,"monotonic",side_effect=[0,13]):
            self.assertIsNone(risk.read_position(KEY,vm=vm))

    def test_api_leaderboard_only_hints(self):
        session = Mock()
        r = session.get.return_value
        r.content = b"example"
        r.json.return_value = [
           {"identifier":KEY,"borrowed":12,"healthFactor":1.02},
           {"identifier":KEY2,"borrowed":0,"healthFactor":1.01},
           {"identifier":"unrelated-01","borrowed":90,"healthFactor":1.01},
           {"identifier":"XLEND-18dc6f-03","borrowed":10,"healthFactor":"NaN"},
        ]
        self.assertEqual(risk.discover(session=session),([KEY],1))
        self.assertTrue(session.get.call_args.kwargs["allow_redirects"] is False)

    def test_nft_fallback_source_filters_and_rotates(self):
        session=Mock()
        response=session.get.return_value
        response.content=b"fixture"
        response.json.side_effect=[[{"identifier":KEY},{"identifier":"wrong-01"}],
                                   [{"identifier":KEY},{"identifier":KEY2}]]
        self.assertEqual(risk.sample_nfts(session=session,bucket=2),[KEY,KEY2])
        self.assertEqual([x.kwargs["params"]["from"] for x in session.get.call_args_list],[0,24])

    def test_flag_is_independent_and_owner_only(self):
        with patch.dict(os.environ,{"ENABLE_XOXNO_PRIVATE_RISK_ALERTS":"true","ADMIN_TELEGRAM_ID":"-123"},clear=True):
            self.assertTrue(risk.enabled())
            self.assertIsNone(risk.owner_id())
        with patch.dict(os.environ,{"ENABLE_XOXNO_LENDING_WATCH":"true"},clear=True):
            self.assertFalse(risk.enabled())

    def test_owner_lookup_requires_one_unit_and_valid_address(self):
        with patch.object(risk.requests, "get") as get:
            r = get.return_value
            r.status_code = 200
            r.content = b"fixture"
            r.json.return_value = [{"address": WALLET, "balance": "1"}]
            self.assertEqual(risk.current_wallet(KEY), WALLET)
            get.assert_called_once_with(f"{risk.NFT_FEED}/{KEY}/accounts",
                                        params={"size": 2}, timeout=4, allow_redirects=False)
            r.json.return_value *= 2
            self.assertIsNone(risk.current_wallet(KEY))
            r.json.return_value = [{"address": WALLET[:-1] + "x", "balance": "1"}]
            self.assertIsNone(risk.current_wallet(KEY))
            get.side_effect = requests.ReadTimeout
            self.assertIsNone(risk.current_wallet(KEY))

    def test_alert_keeps_unresolved_positions(self):
        msg = risk.caption([(KEY, "near", risk.ONE), (KEY2, "eligible", risk.ONE-1)], {KEY: WALLET})
        self.assertIn(f"https://explorer.multiversx.com/accounts/{WALLET}", msg)
        self.assertIn("Portofel deținător: indisponibil la verificare", msg)
        self.assertIn("factor sub 1", msg)


class LiveJob(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        mock = patch.object(risk, "current_wallet", return_value=WALLET)
        self.wallet_lookup = mock.start()
        self.addCleanup(mock.stop)

    async def test_owner_delivery_restart_dedupe_escalation(self):
        with tempfile.TemporaryDirectory() as d, patch.dict(os.environ,{
          "DATA_DIR":d,"ENABLE_XOXNO_PRIVATE_RISK_ALERTS":"true",
          "ADMIN_TELEGRAM_ID":"123","TELEGRAM_GROUP_ID":"456"},clear=True):
            ctx = SimpleNamespace(bot=SimpleNamespace(send_message=AsyncMock(return_value=SimpleNamespace(message_id=7))))
            with patch.object(risk,"collect",return_value=({KEY:(risk.ONE+1,False)},1)):
                await risk.run(ctx)
                await risk.run(ctx)
            ctx.bot.send_message.assert_awaited_once()
            self.assertEqual(ctx.bot.send_message.call_args.kwargs["chat_id"],123)
            self.assertIn("încă neeligibilă",ctx.bot.send_message.call_args.kwargs["text"])
            self.assertIn(WALLET,ctx.bot.send_message.call_args.kwargs["text"])
            path=Path(d)/"xoxno_early_risk_state.json"
            self.assertEqual(risk.load(path),{KEY:"near"})
            with patch.object(risk,"collect",return_value=({KEY:(risk.ONE-1,True)},1)):
                await risk.run(ctx)
                await risk.run(ctx)
            self.assertEqual(ctx.bot.send_message.await_count,2)
            self.assertIn("Eligibilă acum",ctx.bot.send_message.call_args.kwargs["text"])
            self.assertEqual(risk.load(path),{KEY:"eligible"})

    async def test_unknown_delivery_and_corrupt_state(self):
        with tempfile.TemporaryDirectory() as d, patch.dict(os.environ,{
          "DATA_DIR":d,"ENABLE_XOXNO_PRIVATE_RISK_ALERTS":"true","ADMIN_TELEGRAM_ID":"123"},clear=True):
            ctx = SimpleNamespace(bot=SimpleNamespace(send_message=AsyncMock(side_effect=RuntimeError)))
            with patch.object(risk,"collect",return_value=({KEY:(risk.ONE+1,False)},1)):
                await risk.run(ctx)
            path=Path(d)/"xoxno_early_risk_state.json"
            self.assertEqual(risk.load(path),{})
            path.write_text("invalid",encoding="utf-8")
            ctx.bot.send_message.reset_mock()
            await risk.run(ctx)
            ctx.bot.send_message.assert_not_called()

    async def test_only_selected_enrolled_private_recipient_and_independent_retry(self):
        from core import liquidation_access as access

        with tempfile.TemporaryDirectory() as d, patch.dict(os.environ,{
          "DATA_DIR":d,"ENABLE_XOXNO_PRIVATE_RISK_ALERTS":"true",
          "ADMIN_TELEGRAM_ID":"123","XOXNO_PRIVATE_RISK_SECOND_TELEGRAM_ID":"456",
          "TELEGRAM_GROUP_CHAT_ID":"-456"},clear=True):
            self.assertTrue(access.join(access.create_invite(), 789, "other"))
            self.assertIsNone(risk.invited_recipient(123))
            self.assertTrue(access.join(access.create_invite(), 456, "chosen"))
            async def delivery(*, chat_id, text, disable_web_page_preview):
                self.assertTrue(disable_web_page_preview)
                if chat_id == 456 and len(ctx.bot.send_message.call_args_list) == 2:
                    raise RuntimeError("blocked")
                return SimpleNamespace(message_id=7)
            ctx = SimpleNamespace(bot=SimpleNamespace(send_message=AsyncMock(side_effect=delivery)))
            with patch.object(risk,"collect",return_value=({KEY:(risk.ONE+1,False)},1)):
                await risk.run(ctx)
                await risk.run(ctx)
                await risk.run(ctx)
            self.assertEqual([x.kwargs["chat_id"] for x in ctx.bot.send_message.call_args_list],[123,456,456])
            with patch.object(risk,"collect",return_value=({KEY:(risk.ONE-1,True)},1)):
                await risk.run(ctx)
            self.assertEqual([x.kwargs["chat_id"] for x in ctx.bot.send_message.call_args_list][-2:],[123,456])

    async def test_invalid_or_group_second_id_never_becomes_a_target(self):
        with patch.object(risk,"recipient_ids",return_value=[123,456,-456]):
            for raw in ("", "-456", "@username", "123", "789"):
                with patch.dict(os.environ,{"XOXNO_PRIVATE_RISK_SECOND_TELEGRAM_ID":raw},clear=True):
                    self.assertIsNone(risk.invited_recipient(123))

    async def test_saved_username_must_match_current_private_chat_and_stays_pinned(self):
        from core import liquidation_access as access

        with tempfile.TemporaryDirectory() as d, patch.dict(os.environ,{
          "DATA_DIR":d,"ADMIN_TELEGRAM_ID":"123",
          "XOXNO_PRIVATE_RISK_SECOND_USERNAME":"@chosen_user"},clear=True):
            bot = SimpleNamespace(get_chat=AsyncMock())
            self.assertIsNone(await risk.resolve_second_chat(bot,123))
            bot.get_chat.assert_not_called()
            self.assertTrue(access.join(access.create_invite(),456,"Chosen_User"))
            bot.get_chat.return_value = SimpleNamespace(id=456,type="group",username="chosen_user")
            self.assertIsNone(await risk.resolve_second_chat(bot,123))
            bot.get_chat.return_value = SimpleNamespace(id=456,type="private",username="different")
            self.assertIsNone(await risk.resolve_second_chat(bot,123))
            bot.get_chat.return_value = SimpleNamespace(id=456,type="private",username="Chosen_User")
            self.assertEqual(await risk.resolve_second_chat(bot,123),456)
            self.assertTrue(access.join(access.create_invite(),789,"chosen_user"))
            self.assertIsNone(await risk.resolve_second_chat(bot,123))
            self.assertTrue(access.revoke(456))
            bot.get_chat.return_value = SimpleNamespace(id=789,type="private",username="chosen_user")
            self.assertIsNone(await risk.resolve_second_chat(bot,123))
