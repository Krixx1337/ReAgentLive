"""The code verbs (disasm, xrefs, touches, disp-scan, sig-check, sig-bytes and the labels verbs) on the
code helper, `reagentlive-code.exe`, over image snapshots and live ranges fetched through the DLL.

    code = CodeTools(client)
    answer = await code.call('disasm', {'addr': '0x7ff6...', 'count': 8})

Design: the internal design notes
"""
from .helper import PROTOCOL, Helper, find_helper, hashed_copy
from .verbs import LIVE_CAP, TIMEOUTS, VERBS, Answer, CodeTools, pages, parse_live, touched

__all__ = ['Answer', 'CodeTools', 'Helper', 'LIVE_CAP', 'PROTOCOL', 'TIMEOUTS', 'VERBS', 'find_helper', 'hashed_copy',
           'pages', 'parse_live', 'touched']
