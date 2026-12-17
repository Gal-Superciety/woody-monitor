import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from core import multiversx as m


def test_morning_market_report_uses_labeled_live_and_24h_inputs():
    market_data = {
        "elrond-erd-2": {"usd": 4.10, "usd_24h_change": 2.25},
        "bitcoin": {"usd": 65000, "usd_24h_change": 1.1},
    }
    global_data = {
        "data": {
            "market_cap_change_percentage_24h_usd": 0.8,
            "market_cap_percentage": {"btc": 54.2},
        }
    }

    def fake_get_json(url, params=None):
        if url == m.COINGECKO_DAILY_MARKET_API:
            return market_data
        if url == m.COINGECKO_GLOBAL_MARKET_API:
            return global_data
        return None

    trades = [
        {"type": 1, "usd": 12},
        {"type": 1, "usd": 8},
        {"type": -1, "usd": 4},
    ]
    with patch.object(m, "get_json", side_effect=fake_get_json), \
         patch.object(m, "get_best_price", return_value={
             "price_usd": 0.000003, "source": "xExchange WOODY/WEGLD"}), \
         patch.object(m, "get_egld_usd", return_value=4.10), \
         patch.object(m, "_recent_trades", return_value=trades), \
         patch.object(m, "get_public_pool_reserves", return_value=[{}, {}]), \
         patch.object(m, "build_public_liquidity", return_value={
             "totalUsd": 1500, "estimatedPoolCount": 2, "pools": []}):
        report = m.build_morning_market_report_text()
        manual = m.build_morning_market_report_text(on_demand=True)

    assert manual.startswith("📊 *WOODY Market Brief*")
    assert "BTC price change, 24h: *+1.10%*" in manual
    assert "WOODY Morning Market Brief" in report
    assert "Reference price: *$0.0000030000*" in report
    assert "Bot-observed swaps, 24h: *3* · buys 2 / sells 1" in report
    assert "Bot-observed volume: *$24.00* · buys $20.00 / sells $4.00" in report
    assert "Price: *$4.1000* · 24h: *+2.25%*" in report
    assert "Global market cap, 24h: *+0.80%*" in report
    assert "BTC dominance: *54.20%*" in report
    assert "Broad market capitalization and BTC were both up over 24h." in report
    assert "only swaps detected by this bot" in report


def test_morning_market_report_labels_missing_sources_unavailable():
    with patch.object(m, "get_json", return_value=None), \
         patch.object(m, "get_best_price", return_value=None), \
         patch.object(m, "get_egld_usd", return_value=0), \
         patch.object(m, "_recent_trades", return_value=[]), \
         patch.object(m, "get_public_pool_reserves", return_value=[]), \
         patch.object(m, "build_public_liquidity", return_value={
             "totalUsd": None, "estimatedPoolCount": 0, "pools": []}):
        report = m.build_morning_market_report_text()

    assert "Reference price: *unavailable*" in report
    assert "No swaps detected by this bot" in report
    assert "Estimated visible LP liquidity: *unavailable* (0/0 readable pools)." in report
    assert "Price: *unavailable* · CoinGecko 24h: *unavailable*" in report
    assert "Broad-market change data was unavailable." in report


def test_morning_brief_is_scheduled_at_nine_berlin_time():
    queue = Mock()
    with patch.object(m, "ENABLE_MORNING_BRIEF", True), \
         patch.object(m, "MORNING_BRIEF_CHAT_ID", "-1001234567890"), \
         patch.object(m, "MORNING_BRIEF_HOUR", 9), \
         patch.object(m, "MORNING_BRIEF_TIMEZONE", "Europe/Berlin"):
        assert m.register_morning_market_brief(queue)

    args, kwargs = queue.run_daily.call_args
    assert args[0] is m.morning_market_brief_job
    assert kwargs["time"].hour == 9
    assert kwargs["time"].minute == 0
    assert kwargs["time"].tzinfo.key == "Europe/Berlin"
    assert kwargs["days"] == tuple(range(7))


def test_morning_brief_is_not_scheduled_without_target_chat():
    queue = Mock()
    with patch.object(m, "ENABLE_MORNING_BRIEF", True), \
         patch.object(m, "MORNING_BRIEF_CHAT_ID", ""):
        assert not m.register_morning_market_brief(queue)
    queue.run_daily.assert_not_called()


def test_welcome_handler_greets_new_humans_once_and_skips_bots():
    message = SimpleNamespace(
        new_chat_members=[
            SimpleNamespace(full_name="Alice", is_bot=False),
            SimpleNamespace(full_name="MonitorBot", is_bot=True),
            SimpleNamespace(full_name="Bob", is_bot=False),
        ],
        reply_text=AsyncMock(),
    )
    update = SimpleNamespace(
        effective_chat=SimpleNamespace(type="supergroup"),
        effective_message=message,
    )
    with patch.object(m, "ENABLE_COMMUNITY_WELCOME", True):
        asyncio.run(m.community_welcome_handler(update, SimpleNamespace()))

    message.reply_text.assert_awaited_once()
    welcome = message.reply_text.await_args.args[0]
    assert "Alice, Bob have joined" in welcome
    assert "MonitorBot" not in welcome


def test_welcome_handler_ignores_private_chats():
    message = SimpleNamespace(
        new_chat_members=[SimpleNamespace(full_name="Alice", is_bot=False)],
        reply_text=AsyncMock(),
    )
    update = SimpleNamespace(
        effective_chat=SimpleNamespace(type="private"),
        effective_message=message,
    )
    with patch.object(m, "ENABLE_COMMUNITY_WELCOME", True):
        asyncio.run(m.community_welcome_handler(update, SimpleNamespace()))
    message.reply_text.assert_not_awaited()


def test_morning_job_sends_the_generated_report_to_configured_group():
    bot = SimpleNamespace(send_message=AsyncMock())
    context = SimpleNamespace(bot=bot)
    report = "Morning report"
    with patch.object(m, "ENABLE_MORNING_BRIEF", True), \
         patch.object(m, "MORNING_BRIEF_CHAT_ID", "-1001234567890"), \
         patch.object(m, "build_morning_market_report_text", return_value=report):
        asyncio.run(m.morning_market_brief_job(context))

    bot.send_message.assert_awaited_once()
    assert bot.send_message.await_args.kwargs["chat_id"] == "-1001234567890"
    assert bot.send_message.await_args.kwargs["text"] == report

def test_lp_leaderboard_public_messages_are_english():
    wallet = "erd1234567890abcdef"
    pool_name = "xExchange WOODY/EGLD"
    ownership = {
        "pools": [{"status": "readable", "label": pool_name}],
        "holders": [{"wallet": wallet, "pools": [{"pool": pool_name}]}],
    }
    valuation = {
        "holders": [{
            "wallet": wallet,
            "estimated_usd": 21.15,
            "pools": [{"pool": pool_name, "estimated_usd": 21.15}],
        }],
        "pools": [{"status": "verified"}],
    }
    with patch.object(m, "build_live_lp_ownership", return_value=ownership), \
         patch.object(m, "build_global_usd_valuation", return_value=valuation), \
         patch.object(m, "LP_POOLS", [{"status": "active"}]):
        report = m.get_lp_leaderboard_text()

    assert "Live liquidity" in report
    assert "Pools priced: *1/1*" in report
    assert "1 pool" in report
    assert "Lichiditate" not in report
    assert "Pool-uri" not in report
    assert "parțială" not in report


def _marketbrief_update(chat_id=-1001234567890, chat_type="supergroup", user_id=42,
                        sender_chat=None, edited=False):
    return SimpleNamespace(
        effective_chat=SimpleNamespace(id=chat_id, type=chat_type),
        effective_user=SimpleNamespace(id=user_id),
        effective_message=SimpleNamespace(sender_chat=sender_chat),
        edited_message=object() if edited else None,
    )


def test_manual_brief_rejects_non_owner_wrong_chat_private_anonymous_edits_and_args(monkeypatch):
    sender = AsyncMock()
    build = Mock()
    monkeypatch.setattr(m, "ENABLE_MORNING_BRIEF", True)
    monkeypatch.setattr(m, "MORNING_BRIEF_CHAT_ID", "-1001234567890")
    monkeypatch.setattr(m, "ADMIN_TELEGRAM_ID", "42")
    monkeypatch.setattr(m, "build_morning_market_report_text", build)
    context = SimpleNamespace(bot=SimpleNamespace(send_message=sender), bot_data={}, args=[])
    for update in (
        _marketbrief_update(user_id=56),
        _marketbrief_update(chat_id=-1002222222222),
        _marketbrief_update(chat_id=42, chat_type="private"),
        _marketbrief_update(sender_chat=object()),
        _marketbrief_update(edited=True),
    ):
        asyncio.run(m.market_brief_command(update, context))
    context.args = ["-1002222222222"]
    asyncio.run(m.market_brief_command(_marketbrief_update(), context))
    context.args = []
    monkeypatch.setattr(m, "ENABLE_MORNING_BRIEF", False)
    asyncio.run(m.market_brief_command(_marketbrief_update(), context))
    build.assert_not_called()
    sender.assert_not_awaited()


def test_manual_brief_cooldown_deduplicates_and_does_not_change_schedule(monkeypatch):
    sender = AsyncMock()
    build = Mock(return_value="Market report")
    moment = [1000]
    monkeypatch.setattr(m.time, "monotonic", lambda: moment[0])
    monkeypatch.setattr(m, "ENABLE_MORNING_BRIEF", True)
    monkeypatch.setattr(m, "MORNING_BRIEF_CHAT_ID", "-1001234567890")
    monkeypatch.setattr(m, "ADMIN_TELEGRAM_ID", "42")
    monkeypatch.setattr(m, "build_morning_market_report_text", build)
    context = SimpleNamespace(bot=SimpleNamespace(send_message=sender), bot_data={}, args=[])
    update = _marketbrief_update()

    async def run():
        await asyncio.gather(m.market_brief_command(update, context),
                             m.market_brief_command(update, context))
        assert sender.await_count == 1
        build.assert_called_once_with(on_demand=True)
        moment[0] += 299
        await m.market_brief_command(update, context)
        assert sender.await_count == 1
        await m.morning_market_brief_job(context)
        assert sender.await_count == 2  # 09:00 unaffected by the manual cooldown
        build.assert_called_with()
        moment[0] += 1
        await m.market_brief_command(update, context)
        assert sender.await_count == 3

    asyncio.run(run())
    assert sender.await_args.kwargs == {
        "chat_id": "-1001234567890", "text": "Market report",
        "parse_mode": m.ParseMode.MARKDOWN, "disable_web_page_preview": True,
    }


def test_manual_brief_is_registered_and_telegram_command_routes_to_the_group(monkeypatch):
    from telegram import User
    from telegram.ext import ExtBot

    for proxy in ("ALL_PROXY", "HTTP_PROXY", "HTTPS_PROXY"):
        monkeypatch.delenv(proxy, raising=False)
        monkeypatch.delenv(proxy.lower(), raising=False)

    sender = AsyncMock()
    monkeypatch.setattr(ExtBot, "send_message", sender)
    monkeypatch.setattr(m, "TOKEN", "123456:test-token")
    monkeypatch.setattr(m, "USE_WEBHOOKS", False)
    monkeypatch.setattr(m, "validate_runtime_config", Mock())
    monkeypatch.setattr(m, "load_runtime_state", Mock())
    monkeypatch.setattr(m, "ENABLE_MORNING_BRIEF", True)
    monkeypatch.setattr(m, "MORNING_BRIEF_CHAT_ID", "-1001234567890")
    monkeypatch.setattr(m, "ADMIN_TELEGRAM_ID", "42")
    monkeypatch.setattr(m, "build_morning_market_report_text", Mock(return_value="Complete report"))

    def run_without_network(application, **kwargs):
        object.__setattr__(application.bot, "_bot_user",
                           User(123456, "Monitor", True, username="TestWoodyBot"))
        application._initialized = True
        update = m.Update.de_json({
            "update_id": 25,
            "message": {
                "message_id": 12,
                "date": 1797548400,
                "chat": {"id": -1001234567890, "type": "supergroup", "title": "Test group"},
                "from": {"id": 42, "first_name": "Owner", "is_bot": False},
                "text": "/marketbrief@TestWoodyBot",
                "entities": [{"type": "bot_command", "offset": 0, "length": len("/marketbrief@TestWoodyBot")}],
            },
        }, application.bot)

        async def route():
            # Drain tasks without running any startup hooks, jobs, or Telegram network calls.
            application._running = True
            try:
                await application.process_update(update)
                await asyncio.gather(*[task for task in asyncio.all_tasks() if task is not asyncio.current_task()])
            finally:
                application._running = False

        asyncio.run(route())

    monkeypatch.setattr(m.Application, "run_polling", run_without_network)
    m.main()
    sender.assert_awaited_once()
    assert sender.await_args.kwargs["text"] == "Complete report"
    assert sender.await_args.kwargs["chat_id"] == "-1001234567890"


def test_manual_brief_keeps_cooldown_on_uncertain_send(monkeypatch, caplog):
    sender = AsyncMock(side_effect=RuntimeError("test transport error"))
    monkeypatch.setattr(m, "ENABLE_MORNING_BRIEF", True)
    monkeypatch.setattr(m, "MORNING_BRIEF_CHAT_ID", "-1001234567890")
    monkeypatch.setattr(m, "ADMIN_TELEGRAM_ID", "42")
    monkeypatch.setattr(m, "build_morning_market_report_text", Mock(return_value="Complete report"))
    context = SimpleNamespace(bot=SimpleNamespace(send_message=sender), bot_data={}, args=[])
    update = _marketbrief_update()
    asyncio.run(m.market_brief_command(update, context))
    asyncio.run(m.market_brief_command(update, context))
    sender.assert_awaited_once()
    assert "MARKET_BRIEF_MANUAL_FAILED" in caplog.text
    assert "MARKET_BRIEF_MANUAL_SENT" not in caplog.text
    assert "market_brief_manual_in_flight" not in context.bot_data
