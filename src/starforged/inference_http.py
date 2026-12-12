"""Separate connection protection from an optional user inference deadline."""

from http.client import HTTPConnection, HTTPSConnection
import socket
from threading import Timer
from time import monotonic
from urllib.request import HTTPHandler, HTTPSHandler


CONNECT_TIMEOUT = 15


class InferenceWindow:
    def __init__(self, duration: float | None, started: float):
        self.deadline = None if duration is None else started + duration
        self.connected = False
        self.timer = None

    def remaining(self):
        if self.deadline is None:
            return None
        remaining = self.deadline - monotonic()
        if remaining <= 0:
            raise TimeoutError
        return remaining

    def connect_timeout(self):
        remaining = self.remaining()
        return CONNECT_TIMEOUT if remaining is None else min(remaining, CONNECT_TIMEOUT)

    def expired(self):
        return self.deadline is not None and monotonic() >= self.deadline

    def attach(self, connection):
        sock = connection.sock
        remaining = self.remaining()
        sock.settimeout(None)
        self.connected = True
        if remaining is not None:
            # A socket shutdown interrupts even a stalled header or a trickling body.
            def interrupt():
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
            self.timer = Timer(remaining, interrupt)
            self.timer.daemon = True
            self.timer.start()

    def close(self):
        if self.timer is not None:
            self.timer.cancel()

    def handlers(self):
        window = self

        class HTTP(HTTPConnection):
            def connect(self):
                super().connect()
                window.attach(self)

        class HTTPS(HTTPSConnection):
            def connect(self):
                super().connect()
                window.attach(self)

        class Handler(HTTPHandler):
            def http_open(self, request):
                return self.do_open(HTTP, request)

        class SecureHandler(HTTPSHandler):
            def https_open(self, request):
                return self.do_open(HTTPS, request, context=self._context)

        return Handler(), SecureHandler()
