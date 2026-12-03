# Update ReAgentLive

Instructions an AI agent follows to update a workspace's ReAgentLive while
keeping its notes, Lua, `verbs.py` and other MCP entries. Run every step
yourself; ask the user only where a step says to. Never mix a new DLL with
an old Python package or helper.

## Checkout

See what is coming without changing anything:

```powershell
git -C C:\reagentlive status --short
git -C C:\reagentlive fetch --prune
git -C C:\reagentlive log --oneline HEAD..@{u}
```

Local changes: stop and ask the user. Empty log: already up to date, stop.
Otherwise note `git -C C:\reagentlive rev-parse --short HEAD` for rollback,
summarize the incoming commits, and on the user's yes (after they close
any target that has the DLL loaded):

```powershell
git -C C:\reagentlive pull --ff-only
C:\reversing\my-target\.reagentlive\venv\Scripts\python.exe -m pip install --upgrade "C:\reagentlive[mcp]"
```

If the venv's path changed, rewrite the status window's command (the
on/off switch is kept):
`<venv>\Scripts\python.exe -I -m reagentlive.setup console`.

Verify `bin/` against `SHA256SUMS.txt` as in
[setup](setup.md#2a-install-from-a-checkout). To roll back, check
out the noted commit and reinstall.

## Release bundle

Extract the new release into a new folder; keep the old one while a
target, MCP server or IDA session may still use it. Read its breaking
changes, then:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File C:\reagentlive\new-release\setup.ps1 -Action Update -Project C:\reversing\my-target -ReleaseDir C:\reagentlive\new-release
```

It verifies and installs the bundle in a separate environment and selects
it only once its checks pass; a failure leaves the old one selected. It
keeps the workspace's profile, approval, loader and client unless you pass
new ones, and points `console.json`'s command at the new environment. To roll back, run `Update` with the old bundle's folder. Delete
old bundles only once nothing uses them.

## After either

- Restart the target before loading the new DLL; nothing replaces a DLL
  already loaded.
- Restart or reload the MCP client.
- IDA: run `python -I <checkout or bundle>\ida\ida_setup.py`; on `stale`
  rerun it with `--install`. In an open IDA, `rl.reload()` or restart it.
- Check: `status --prefix <prefix>` (checkout), or `setup.ps1 -Action
  Check` from the new bundle, with `-Live` once the user loaded the DLL.

## Report

An update on disk is not a live replacement inside the target:

```text
┌─ ReAgentLive update complete ─────────────────────────┐
│  ✓ Version   <old> → <new>                            │
│  ✓ Workspace <project>                                │
│  ✓ Changes   <brief summary>                          │
│  ✓ Check     <installed check; live status if run>    │
│  ✓ IDA       <current / reinstalled / skipped>        │
│                                                       │
│  ⚡ Still to do: <restart target & reload DLL,        │
│     reload MCP client, restart IDA, or "nothing">     │
└───────────────────────────────────────────────────────┘
```
