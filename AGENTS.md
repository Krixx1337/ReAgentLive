# Working on ReAgentLive public

This repository owns Python, Lua, IDA integration, setup and user docs.
Native agent/helper binaries are built privately; there is no public C++ SDK.

## Development

Use Python 3.11+. From the repository root:

```powershell
python -m pip install ".[mcp,test]"
python -m pytest
```

The canonical Lua sources live in `lua/`. Packaging maps them into the
wheel; never maintain a second source copy under the Python package.
`python python/tests/check_wheel.py <wheel-or-source-archive>` verifies an
installed distribution outside the checkout.

## Rules

- Source-only tests need no private files, native compiler or running target.
- Release setup uses matched bundles, not the development checkout's binaries.
- Keep native implementation, private host names and local paths out of this repo.
- Preserve unrelated workspace configuration and user-owned scripts during setup.
- Live injection and gameplay are the user's tests; report synthetic checks separately.
- Document behavior in `docs/`, agent procedures in `docs/agents/`, and
  investigation rules in `.claude/skills/reagentlive/`.
- No compatibility aliases or settings migrations. Breaking changes say what to change.
- Commit and push only when asked. Use conventional commits and stage files by name.
