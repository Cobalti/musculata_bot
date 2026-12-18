import concurrent.futures
import threading
import time
from unittest.mock import patch

import pytest
import requests
import telegram_transport as relay


@pytest.mark.parametrize('url,options', [
    ('https://api.telegram.org/', {'verify': False}),
    ('https://api.telegram.org/', {'proxies': {'https': 'http://example.invalid'}}),
    ('https://api.telegram.org/', {'allow_redirects': True}),
    ('http://api.telegram.org/', {}),
    ('https://example.invalid/', {}),
])
def test_closed_transport(url, options):
    with patch.object(requests.Session, 'request') as send:
        with pytest.raises(requests.ConnectionError):
            relay.get(url, **options)
        send.assert_not_called()


def test_no_direct_fallback(monkeypatch):
    monkeypatch.setattr(relay.socket, 'getaddrinfo', lambda *a, **k: [(0,0,0,0,('192.0.2.1',443))])
    with patch.object(requests.Session, 'request') as send:
        with pytest.raises(requests.ConnectionError):
            relay.get('https://api.telegram.org/')
        send.assert_not_called()


def test_session_limits(monkeypatch):
    seen = set()
    lock = threading.Lock()
    monkeypatch.setattr(relay, 'check_route', lambda: None)
    def send(self, method, url, **kw):
        assert self.trust_env is False and kw['verify'] and not kw['allow_redirects']
        with lock:
            seen.add(id(self))
        time.sleep(.02)
        return True
    monkeypatch.setattr(requests.Session, 'request', send)
    with concurrent.futures.ThreadPoolExecutor(5) as pool:
        assert all(pool.map(relay.post, ['https://api.telegram.org/'] * 12))
    assert len(seen) == 2


def test_no_replay_after_failure(monkeypatch):
    monkeypatch.setattr(relay, 'check_route', lambda: None)
    with patch.object(requests.Session, 'request', side_effect=requests.Timeout) as send:
        with pytest.raises(requests.Timeout):
            relay.post('https://api.telegram.org/')
        assert send.call_count == 1
