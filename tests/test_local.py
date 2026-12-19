import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import local


@pytest.mark.parametrize("configured_name, actual_name, webhook_url", [
    ("musculataclub_bot", "musculataclub_bot", ""),
    ("test_musculata_bot", "musculataclub_bot", ""),
    ("test_musculata_bot", "different_test_bot", ""),
    ("test_musculata_bot", "test_musculata_bot", "https://example.invalid/webhook"),
])
def test_local_start_rejects_wrong_bot_or_existing_webhook(
    monkeypatch, tmp_path, configured_name, actual_name, webhook_url,
):
    (tmp_path / ".env.local").write_text(
        f"TEST_BOT_TOKEN=123456:unit-test\nTEST_BOT_USERNAME={configured_name}\n", encoding="utf-8",
    )
    telegram = Mock()
    telegram.get_me.return_value = SimpleNamespace(username=actual_name)
    telegram.get_webhook_info.return_value = SimpleNamespace(url=webhook_url)
    create_bot = Mock(return_value=telegram)
    start = Mock()
    monkeypatch.setattr(local, "ROOT", tmp_path)
    monkeypatch.setattr(local, "TeleBot", create_bot)
    monkeypatch.setattr(local.runpy, "run_module", start)

    with pytest.raises(SystemExit):
        local.main()

    if configured_name == local.PRODUCTION_BOT_USERNAME:
        create_bot.assert_not_called()
    elif configured_name != actual_name:
        telegram.get_webhook_info.assert_not_called()
    telegram.remove_webhook.assert_not_called()
    telegram.set_my_commands.assert_not_called()
    start.assert_not_called()
    assert not (tmp_path / ".local-data").exists()


def test_local_polling_isolates_settings_and_databases(tmp_path):
    (tmp_path / ".env.local").write_text(
        "TEST_BOT_TOKEN=123456:unit-test\nTEST_BOT_USERNAME=@Test_Musculata_Bot\n", encoding="utf-8",
    )
    script = """
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import dotenv
import requests
from telebot import TeleBot

import local

local.ROOT = Path(sys.argv[1]).resolve()
dotenv.load_dotenv = Mock(side_effect=AssertionError("Production .env must not be loaded"))
requests.sessions.Session.send = Mock(side_effect=AssertionError("Unexpected external HTTP request"))
TeleBot.get_me = Mock(return_value=SimpleNamespace(username="Test_Musculata_Bot"))
TeleBot.get_webhook_info = Mock(return_value=SimpleNamespace(url=""))
TeleBot.remove_webhook = Mock()
TeleBot.set_my_commands = Mock()
TeleBot.infinity_polling = Mock()
run_module = local.runpy.run_module

def check_polling(module, **kwargs):
    assert module == "main" and kwargs == {"run_name": "__main__"}
    import health_check
    import catalog_sync
    catalog_sync.start = Mock()
    health_check._check_telegram_api = Mock(return_value=(True, "test"))
    health_check.start_periodic_check = Mock()
    app = run_module(module, **kwargs)
    import config
    import integrations
    assert app["bot"].token == "123456:unit-test"
    assert app["bot"].threaded
    assert app["referral_link"](101) == "https://t.me/test_musculata_bot?start=101"
    assert config.ADMIN_CHAT_ID == ""
    assert config.ORDER_CHANNEL_ID is None and config.ORDER_CHAT_ID is None
    assert config.PUBLIC_WEBHOOK_URL == ""
    assert not app["payments"].is_configured()
    assert not app["payment_test"].enabled()
    assert integrations.create_order(101, [1])["status"] == "error"
    assert app["oath_sync"].X_BOT_TOKEN == ""
    assert health_check._check_databases()[0]
    assert Path(config.ANALYTICS_FILE) == local.ROOT / ".local-data" / "analytics.csv"

local.runpy.run_module = check_polling
local.main()
TeleBot.infinity_polling.assert_called_once()
TeleBot.remove_webhook.assert_not_called()
requests.sessions.Session.send.assert_not_called()
"""
    environment = {
        **os.environ,
        "PYTHONUTF8": "1",
        "PYTHONIOENCODING": "utf-8",
        "BOT_TOKEN": "999999:not-the-test-bot",
        "ADMIN_CHAT_ID": "999",
        "ORDER_CHANNEL_ID": "-1001",
        "ORDER_CHAT_ID": "-1002",
        "X_BOT_TOKEN": "inherited-test-value",
        "YOOKASSA_PROVIDER_TOKEN": "inherited-test-value",
        "YOOKASSA_TEST_PROVIDER_TOKEN": "123:TEST:dummy",
        "YOOKASSA_TEST_USER_ID": "101",
        "PUBLIC_WEBHOOK_URL": "https://example.invalid",
        "MUSCULATA_DATA_DIR": str(tmp_path / "wrong-data"),
    }
    result = subprocess.run(
        [sys.executable, "-c", script, str(tmp_path)],
        cwd=Path(local.__file__).resolve().parent,
        env=environment, capture_output=True, encoding="utf-8", timeout=30,
    )
    assert result.returncode == 0, (
        f"Child process exited with code {result.returncode}\n"
        f"stdout:\n{result.stdout or ''}\n"
        f"stderr:\n{result.stderr or ''}"
    )
    data_dir = tmp_path / ".local-data"
    assert {path.name for path in data_dir.glob("*.db")} == {
        "orders.db", "subscriptions.db", "referrals.db", "consent.db", "pack4.db", "oath_events.db",
    }
    assert (data_dir / "logs" / "bot.log").is_file()
    assert (data_dir / "health_status.json").is_file()
    assert not (tmp_path / "wrong-data").exists()
