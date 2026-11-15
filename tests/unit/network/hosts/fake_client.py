"""A scripted stand-in for FileHostClient, for adapter tests.

No network: every request pops the next scripted (status, headers, body)
answer. An entry may also be a callable taking the Call and returning the
answer (or raising), for tests that need to block or fail a request.
"""

from collections import namedtuple

Call = namedtuple("Call", "method url headers body follow_redirects reauth")

# What FileHostClient.send_file returns (the fields of its _Response).
Sent = namedtuple("Sent", "status body header_text effective_url", defaults=(b"", "", ""))


class FakeClient:
    def __init__(self, responses=None, key="KEY123", clock=None, send_results=None):
        self.responses = list(responses or [])
        self.auth_token = key
        self.host_id = "1fichier"
        self.calls = []
        self.times = []      # clock.monotonic() at each request, when a clock is given
        self.logs = []
        self.sent = []
        self.send_results = list(send_results or [])
        self.clock = clock

    def _log_callback(self, msg, level="info"):
        self.logs.append((level, msg))

    def request(self, method, url, *, headers=None, body=None, follow_redirects=True,
                count_bandwidth=True, timeout=60, reauth=True):
        call = Call(method, url, dict(headers or {}), body, follow_redirects, reauth)
        self.calls.append(call)
        if self.clock is not None:
            self.times.append(self.clock.monotonic())
        if not self.responses:
            raise AssertionError(f"unexpected request: {method} {url}")
        answer = self.responses.pop(0)
        if callable(answer):
            answer = answer(call)
        return answer

    def send_file(self, url, file_path, **kwargs):
        kwargs = {"url": url, "file_path": file_path, **kwargs}
        self.sent.append(kwargs)
        if not self.send_results:
            raise AssertionError("unexpected send_file")
        result = self.send_results.pop(0)
        if callable(result):
            result = result(kwargs)
        if isinstance(result, BaseException):
            raise result
        return result
