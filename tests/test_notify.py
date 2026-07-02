"""bot/notify.py — shared Telegram sender (order-free; used by signal bot AND live bot)."""
import urllib.request

from bot import notify


def test_unconfigured_prints_and_does_not_raise(monkeypatch, capsys):
    monkeypatch.delenv("TELEGRAM_TOKEN", raising=False)
    monkeypatch.delenv("TELEGRAM_CHAT_ID", raising=False)
    notify.send_telegram("hello")
    out = capsys.readouterr().out
    assert "hello" in out and "(Telegram not set)" in out


def test_configured_posts_to_api_and_swallows_errors(monkeypatch):
    monkeypatch.setenv("TELEGRAM_TOKEN", "T-DO-NOT-USE")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "42")
    seen = {}

    def fake_urlopen(req, timeout=0):
        seen["url"] = req.full_url
        seen["data"] = req.data
        raise OSError("network down")  # must be swallowed

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    notify.send_telegram("msg")          # no raise
    assert "T-DO-NOT-USE" in seen["url"] and b"msg" in seen["data"]


def test_signalbot_reexports_notify_sender():
    import bot.signalbot as sb
    assert sb.send_telegram is notify.send_telegram
