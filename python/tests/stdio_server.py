"""`python -m reagentlive mcp` as a child process for the lifecycle tests: JSON-RPC over its stdio, and its
CPU time from GetProcessTimes."""
from __future__ import annotations

import ctypes
import json
import os
import pathlib
import queue
import subprocess
import sys
import threading
import time
from ctypes import wintypes

PYTHON_ROOT = pathlib.Path(__file__).resolve().parents[1]

_k32 = ctypes.WinDLL('kernel32', use_last_error=True)
_k32.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
_k32.GetProcessTimes.restype = wintypes.BOOL


def cpu_seconds(process: subprocess.Popen) -> float:
    """User plus kernel time the process has used."""
    times = [wintypes.FILETIME() for _ in range(4)]
    if not _k32.GetProcessTimes(int(process._handle), *[ctypes.byref(t) for t in times]):
        raise OSError(ctypes.get_last_error(), 'GetProcessTimes')
    kernel, user = times[2], times[3]
    return sum(((t.dwHighDateTime << 32) | t.dwLowDateTime) for t in (kernel, user)) / 1e7


def env(**extra) -> dict:
    out = dict(os.environ, REAGENTLIVE_LOG='')
    out['PYTHONPATH'] = os.pathsep.join(filter(None, [str(PYTHON_ROOT), os.environ.get('PYTHONPATH')]))
    out.update(extra)
    return out


def untargeted(answer: tuple[bool, str]) -> tuple[bool, str]:
    """An answer's (ok, text) with the `target` key the server heads it with taken out."""
    ok, text = answer
    try:
        doc = json.loads(text)
    except ValueError:
        return answer
    if isinstance(doc, dict) and 'target' in doc:
        del doc['target']
        if list(doc) == ['result']:
            doc = doc['result']
        text = json.dumps(doc, ensure_ascii=False, separators=(',', ':'))
    return ok, text


def command(*args) -> list[str]:
    return [sys.executable, '-m', 'reagentlive', 'mcp', *args]


class Server:
    """One server child; `stdin` may be a handle the test owns (then `rpc` is not available)."""

    # The 2026-07-28 per-request envelope: an `envelope` client sends it on every request and no initialize.
    ENVELOPE = {'io.modelcontextprotocol/protocolVersion': '2026-07-28',
                'io.modelcontextprotocol/clientCapabilities': {},
                'io.modelcontextprotocol/clientInfo': {'name': 'test', 'version': '1'}}

    def __init__(self, *args, stdin=subprocess.PIPE, cwd=None, extra_env=None, envelope: bool = False):
        self.envelope = envelope
        self.process = subprocess.Popen(command(*args), stdin=stdin, stdout=subprocess.PIPE,
                                        stderr=subprocess.PIPE, env=env(**(extra_env or {})), cwd=cwd)
        self.messages: queue.Queue = queue.Queue()
        self.next_id = 0
        self.stderr = []
        self.notifications: list = []
        self.answers: dict = {}
        threading.Thread(target=self._read, daemon=True).start()
        threading.Thread(target=self._read_stderr, daemon=True).start()

    def _read(self):
        for line in self.process.stdout:
            try:
                self.messages.put(json.loads(line))
            except ValueError:
                pass
        self.messages.put(None)

    def _read_stderr(self):
        for line in self.process.stderr:
            self.stderr.append(line.decode('utf-8', 'replace'))

    def send(self, message: dict):
        self.process.stdin.write((json.dumps(message) + '\n').encode())
        self.process.stdin.flush()

    def request(self, method: str, params: dict | None = None) -> int:
        """Sends a request without waiting; `answer(id)` waits for it."""
        self.next_id += 1
        if self.envelope:
            params = {**(params or {}), '_meta': dict(self.ENVELOPE)}
        self.send({'jsonrpc': '2.0', 'id': self.next_id, 'method': method, **({'params': params} if params else {})})
        return self.next_id

    def answer(self, wanted: int, timeout: float = 20.0) -> dict:
        if wanted in self.answers:
            return self.answers.pop(wanted)
        end = time.monotonic() + timeout
        while True:
            message = self.messages.get(timeout=max(end - time.monotonic(), 0.01))
            if message is None:
                raise RuntimeError('the server closed its stdout: ' + ''.join(self.stderr)[-2000:])
            if 'id' not in message:
                self.notifications.append(message)
            elif message['id'] == wanted:
                return message
            else:
                self.answers[message['id']] = message

    def rpc(self, method: str, params: dict | None = None, timeout: float = 20.0) -> dict:
        return self.answer(self.request(method, params), timeout)

    def text_of(self, answer: dict) -> tuple[bool, str]:
        result = answer['result']
        return not result.get('isError', False), result['content'][0]['text']

    def wait_notification(self, method: str, timeout: float = 20.0) -> bool:
        """Reads messages until a notification `method` arrives (answers are kept for `answer`)."""
        end = time.monotonic() + timeout
        while not any(note.get('method') == method for note in self.notifications):
            try:
                message = self.messages.get(timeout=max(end - time.monotonic(), 0.01))
            except queue.Empty:
                return False
            if message is None:
                return False
            if 'id' in message:
                self.answers[message['id']] = message
            else:
                self.notifications.append(message)
        return True

    def initialize(self):
        if self.envelope:
            return None   # this era has no handshake
        answer = self.rpc('initialize', {'protocolVersion': '2025-06-18', 'capabilities': {},
                                         'clientInfo': {'name': 'test', 'version': '1'}})
        self.send({'jsonrpc': '2.0', 'method': 'notifications/initialized'})
        return answer

    def call(self, name: str, arguments: dict | None = None, timeout: float = 20.0) -> tuple[bool, str]:
        return self.text_of(self.rpc('tools/call', {'name': name, 'arguments': arguments or {}}, timeout))

    def value(self, name: str, arguments: dict | None = None, timeout: float = 20.0) -> tuple[bool, str]:
        """call's answer without the `target` that heads it: the value's own JSON text."""
        return untargeted(self.call(name, arguments, timeout))

    def tools(self) -> list[str]:
        return [tool['name'] for tool in self.rpc('tools/list')['result']['tools']]

    def cpu_over(self, seconds: float) -> float:
        """CPU seconds the server used over `seconds` of wall time."""
        before = cpu_seconds(self.process)
        time.sleep(seconds)
        return cpu_seconds(self.process) - before

    def exited_within(self, seconds: float) -> bool:
        try:
            self.process.wait(seconds)
            return True
        except subprocess.TimeoutExpired:
            return False

    def kill(self):
        if self.process.poll() is None:
            self.process.kill()
            self.process.wait(10)
