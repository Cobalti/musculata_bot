"""Process-local pool, used only inside the Selectel bot units."""
import queue
import socket
import threading
from urllib.parse import urlsplit

import requests
from telebot import apihelper

_sessions = queue.Queue(maxsize=2)
_capacity = threading.BoundedSemaphore(10)
for _ in range(2):
    session = requests.Session()
    session.trust_env = False
    _sessions.put(session)


def check_route():
    addresses = {info[4][0] for info in socket.getaddrinfo(
        "api.telegram.org", 443, type=socket.SOCK_STREAM)}
    if addresses != {"127.0.0.2"}:
        raise requests.ConnectionError("Telegram relay unavailable")


def request(method, url, **options):
    dest = urlsplit(url)
    if (dest.scheme != "https" or dest.netloc != "api.telegram.org"
            or options.get("proxies") or options.get("verify", True) is not True
            or options.get("stream") or options.get("allow_redirects")):
        raise requests.ConnectionError("Disallowed Telegram transport")
    if not _capacity.acquire(blocking=False):
        raise requests.Timeout("Telegram queue full")
    try:
        try:
            client = _sessions.get(timeout=8)
        except queue.Empty:
            raise requests.Timeout("Telegram queue timeout") from None
        try:
            check_route()
            options.update(verify=True, allow_redirects=False)
            options.setdefault("timeout", (10, 25))
            return client.request(method, url, **options)
        finally:
            client.cookies.clear()
            _sessions.put_nowait(client)
    finally:
        _capacity.release()


def post(url, **options):
    return request("POST", url, **options)


def get(url, **options):
    return request("GET", url, **options)


exceptions = requests.exceptions


def configure():
    check_route()
    apihelper.CUSTOM_REQUEST_SENDER = request
    apihelper.RETRY_ON_ERROR = False
