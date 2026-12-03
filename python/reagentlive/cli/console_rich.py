"""The console's Rich screens (`reagentlive console` on a terminal with Rich). player_screen: the player view
(console.player_lines) styled. screen (--details): the plain screen's content (console.py) with colour. Per
agent a panel: a header (exe, pid, connected/waiting/gone, uptime, tick armed and its rate, the mods' share of
the tick, Lua used/cap) and its sessions as a table, the state coloured (running
green; waiting, paused yellow; off, stopping red; starting cyan; a mod's overruns a yellow note); then the latest events, errors red and
warnings yellow, a session's repeated notes folded ("x12"); and the footer of a console closing with its game.

Text from the target (names, notes, reasons, events) is untrusted: it only ever goes into Text objects, never
into markup, so "[red]" in a mod's note prints as is; the board reader already turned control characters
(escape codes among them) into spaces.
"""
from __future__ import annotations

from rich import box
from rich.console import Group
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from . import console
from . import console_words as words

STATE_STYLES = {'running': 'green', 'starting': 'cyan', 'waiting': 'yellow', 'paused': 'yellow',
                'off': 'bold red', 'stopping': 'red', 'stopped': 'red', 'queued': 'dim', 'idle': 'dim',
                'closing': 'dim'}
AGENT_STYLES = {'live': 'green', 'waiting': 'yellow', 'unreadable': 'red', 'gone': 'red'}
LEVEL_STYLES = {'error': 'red', 'warn': 'yellow', 'ok': 'green', '': ''}


def _text(value) -> Text:
    return Text('-' if value is None or value == '' else str(value))


def header(agent: dict, verbose: bool) -> Text:
    """The agent's line: exe pid N  state  up T  tick armed, R/s  mods N, X us (Y% of tick)  Lua a/b MiB."""
    out = Text()
    out.append(str(agent.get('exe') or agent['prefix']), style='bold')
    out.append(f" pid {agent['pid']}  ")
    state = agent['state']
    out.append(console.AGENT_STATES.get(state, state), style=AGENT_STYLES.get(state, ''))
    if agent.get('why'):
        out.append(f": {agent['why']}", style=AGENT_STYLES.get(state, ''))
    if agent.get('uptime_ms') is not None:
        out.append(f"  up {words.span(agent['uptime_ms'])}")
    if 'tick' in agent:
        age, rate = agent.get('last_engine_tick_age_ms'), agent.get('ticks_per_second')
        armed = age is not None and age < console.ARMED_MS
        out.append('  tick ')
        out.append('armed' if armed else 'not armed', style='green' if armed else 'yellow')
        if rate is not None:
            out.append(f', {rate:g}/s')
    if agent.get('tick_budget_us'):
        share = 100 * agent['mod_cost_us'] / agent['tick_budget_us']
        out.append(f"  mods {agent['mods']}, {agent['mod_cost_us']} us (")
        out.append(f'{share:.0f}% of tick', style='red' if share >= 50 else 'yellow' if share >= 25 else '')
        out.append(')')
    if agent.get('lua_cap_bytes'):
        used = agent['lua_bytes'] / agent['lua_cap_bytes']
        out.append(f"  Lua {console._mib(agent['lua_bytes'])}/{console._mib(agent['lua_cap_bytes'])} MiB",
                   style='red' if used >= 0.9 else 'yellow' if used >= 0.75 else '')
    if verbose:
        if 'generation' in agent:
            out.append(f"\nprefix {agent['prefix']}  gen {agent['generation']}  build {agent.get('build') or '?'}  "
                       f"endpoint {agent.get('endpoint') or '-'}", style='dim')
        if 'tick' in agent:
            age = agent.get('last_engine_tick_age_ms')
            out.append(f"\ntick {agent['tick']} ({agent.get('last_tick')}), engine tick "
                       f"{'-' if age is None else f'{age} ms ago'}", style='dim')
        if 'connections' in agent:
            out.append(f"\nconnections {agent['connections']}  sessions {agent['sessions']}", style='dim')
    return out


def sessions(rows: list[dict], verbose: bool) -> Table:
    columns = console.COLUMNS + (console.VERBOSE_COLUMNS if verbose else ())
    table = Table(box=box.SIMPLE_HEAD, show_edge=False, pad_edge=False, header_style='bold')
    for name, _ in columns:
        table.add_column(name, justify='right' if name not in ('NAME', 'STATE', 'OWNER') else 'left', no_wrap=True)
    table.add_column('REASON / NOTE', overflow='fold')
    for row in rows:
        cells = [_text(cell) for cell in console.row_cells(row, verbose)]
        cells[1].stylize(STATE_STYLES.get(row['state'], ''))
        if row['name'].startswith('mod:') and row['strikes']:
            cells[2].stylize('red' if row['strikes'] >= 3 else 'yellow')
        tail = Text()
        if row.get('reason'):
            tail.append(row['reason'], style='red' if row['state'] == 'off' else 'yellow')
        if slow := console.slow_note(row):
            tail.append(('  ' if tail else '') + slow, style='yellow')
        if row['note']:
            tail.append(('  ' if tail else '') + row['note'])
        table.add_row(*cells, tail)
    return table


def agent_panel(agent: dict, verbose: bool) -> Panel:
    parts = [header(agent, verbose)]
    rows = agent.get('rows') or []
    if rows:
        parts.append(sessions(rows, verbose))
    hidden = agent.get('sessions', 0) - len(rows)
    if hidden > 0:
        parts.append(Text(f"(+{hidden} sessions past the board's rows)", style='dim'))
    return Panel(Group(*parts), box=box.ROUNDED, border_style=AGENT_STYLES.get(agent['state'], ''))


def events_panel(events, limit: int | None = None) -> Panel:
    """The latest events, the newest `limit` of them when given."""
    lines = []
    entries = list(events.entries())
    for text, count, level in entries[-limit:] if limit else entries:
        line = Text(text, style=LEVEL_STYLES.get(level, ''))
        if count > 1:
            line.append(f' (x{count})', style='dim')
        lines.append(line)
    return Panel(Group(*lines) if lines else Text('none yet', style='dim'), title='events', title_align='left',
                 box=box.ROUNDED, border_style='dim')


def screen(snapshot: dict, events, *, prefix: str | None, pid: int | None, verbose: bool = False,
           footer: list[str] | None = None, footer_level: str = '', height: int | None = None) -> Group:
    """The whole screen as one renderable. height (the terminal's lines): the events are cut to what fits, at
    least 3, so the live view never crops the newest."""
    parts = [Text(console.title(prefix, pid), style='bold')]
    agents = snapshot['agents']
    if not agents:
        parts.append(Text('waiting for an agent...', style='yellow'))
    parts.extend(agent_panel(agent, verbose) for agent in agents)
    limit = None
    if height:
        used = 1 + (0 if agents else 1) + 2 + (len(footer) + 2 if footer else 0)
        for agent in agents:
            rows = len(agent.get('rows') or [])
            used += 3 + (3 if verbose else 0) + (rows + 2 if rows else 0)
        limit = max(3, height - used - 1)
    parts.append(events_panel(events, limit))
    if footer:
        style = LEVEL_STYLES.get(footer_level, '')
        parts.append(Panel(Text('\n'.join(footer)), box=box.ROUNDED, border_style=style, style=style))
    return Group(*parts)


def player_screen(snapshot: dict, events, *, symbols: dict, width: int = 80, footer: list[str] | None = None,
                  footer_level: str = '', closed: bool = False, height: int | None = None) -> Group:
    """The player view (console.player_lines) as Text lines, each piece styled; game text stays literal."""
    lines = console.player_lines(snapshot, events, symbols=symbols, width=width, footer=footer,
                                 footer_level=footer_level, closed=closed, height=height)
    out = []
    for line in lines:
        text = Text()
        for piece, style in line:
            text.append(piece, style=style or None)
        out.append(text)
    return Group(*out)
