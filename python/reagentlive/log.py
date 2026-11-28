"""The Python log: one JSONL record per call (the usage record of the
observability design), carrying the agent's `request_id` so it joins the DLL
log's records for the same call.

Where: `REAGENTLIVE_LOG`, else `logs\\client-v2.jsonl` under the data folder (`paths.py`);
an empty value turns it off. A record that cannot be written is dropped: the
log never fails a call.
"""
from __future__ import annotations

import json
import os
from datetime import datetime

from .client.client import text_hash
from .paths import under

FAILED_CHUNK_CHARS = 4000
MESSAGE_CHARS = 500


def default_path() -> str | None:
    if 'REAGENTLIVE_LOG' in os.environ:
        return os.environ['REAGENTLIVE_LOG'] or None
    return under('logs', 'client-v2.jsonl')


class CallLog:
    def __init__(self, path: str | None = None, client: str = 'python'):
        self.path = default_path() if path is None else (path or None)
        self.client = f'{client}-{os.getpid()}'

    def record(self, tool: str, outcome, rendered=None, *, session: str | None = None, target: int | None = None,
               **extra) -> dict:
        """The record for one call (`outcome` a client Outcome, `rendered` its budget rendering)."""
        envelope = outcome.envelope
        chunk = outcome.chunk
        record = {
            'time': datetime.now().astimezone().isoformat(timespec='milliseconds'),
            'client': self.client, 'tool': tool, 'session': session, 'pid': target,
            'request_id': outcome.request_id or None, 'generation': outcome.generation,
            'chunk_hash': text_hash(chunk) if chunk is not None else None, 'chunk_chars': len(chunk) if chunk is not None else 0,
            'file': [{'path': source.path, 'hash': source.hash, 'chars': len(source.text)}
                     for source in outcome.sources] or None,
            'ok': outcome.ok, 'error_kind': outcome.error_kind,
            'duration_ms': outcome.duration_ms, 'bytes': outcome.bytes,
        }
        first, last = envelope.get('first_tick'), envelope.get('last_tick')
        if isinstance(first, int) and isinstance(last, int):
            record['ticks'] = last - first + 1
        for key in ('held_us', 'thread'):
            if envelope.get(key) is not None:
                record[key] = envelope[key]
        if rendered is not None:
            for key in ('chars', 'returned', 'digest', 'truncated', 'total', 'shown'):
                if key in rendered.log:
                    record[key] = rendered.log[key]
        if outcome.notices:
            record['notices'] = outcome.notices
        if not outcome.ok:
            error = envelope.get('error') or {}
            record['message'] = str(error.get('message', ''))[:MESSAGE_CHARS]
            if chunk is not None:
                record['chunk_text'] = chunk[:FAILED_CHUNK_CHARS]
        record.update(extra)
        record = {key: value for key, value in record.items() if value is not None}
        self.write(record)
        return record

    def write(self, record: dict):
        if not self.path:
            return
        try:
            os.makedirs(os.path.dirname(os.path.abspath(self.path)), exist_ok=True)
            with open(self.path, 'a', encoding='utf-8') as handle:
                handle.write(json.dumps(record, ensure_ascii=False, separators=(',', ':')) + '\n')
        except OSError:
            pass

