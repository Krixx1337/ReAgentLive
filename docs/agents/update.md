# Update a ReAgentLive installation

Instructions an AI agent follows to update an existing ReAgentLive workspace
while preserving its notes and scripts. Run every step yourself; ask the user
only where a step says to.

## 1. Preview checkout (using `bin/`)

First check local status and preview what is coming without changing anything:

```powershell
git -C C:\reagentlive status --short
git -C C:\reagentlive fetch --prune
git -C C:\reagentlive log --oneline HEAD..@{u}
```

If there are local changes, stop and ask the user. If the log is empty, report
that it is already up to date and stop. Otherwise record the current commit
(`git -C C:\reagentlive rev-parse --short HEAD`) for rollback, summarize the
incoming commits for the user, and on their yes:

1. Ask the user to close any target or helper still locking files in `bin/`.
2. Pull, verify `bin/SHA256SUMS.txt`, and reinstall into the workspace venv:

```powershell
git -C C:\reagentlive pull --ff-only
C:\reversing\my-target\.reagentlive\venv\Scripts\python.exe -m pip install --upgrade "C:\reagentlive[mcp]"
```

Do not mix an updated DLL from `bin/` with an old Python package or helper.
User Lua, `verbs.py`, notes and unrelated MCP entries stay in place.
To roll back on failure, run `git -C C:\reagentlive checkout <old-commit>` and
reinstall into the venv.

Restart the target before loading the updated DLL (`bin/reagentlive-core.dll`
or `bin/reagentlive-unreal.dll`), and restart/reload the MCP client. If IDA
support is used, check `python -I C:\reagentlive\ida\ida_setup.py` (rerun with
`--install` if `stale`, and restart IDA or run `rl.reload()` in IDA's Python
console). Then verify with `python -I -m reagentlive status --prefix <prefix>`.

## 2. Release ZIP bundle (when available)

Read the workspace's `reagentlive.json`. Download and extract the selected
matched release into a new directory. Keep the old bundle intact while
the old agent, MCP process or IDA session may still use it.

Review the new release's breaking changes. Do not mix the new DLL with an
old wheel or helper. The [setup procedure](setup.md) describes prerequisites
and client-specific steps.

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File C:\reagentlive\new-release\setup.ps1 -Action Update -Project C:\reversing\my-target -ReleaseDir C:\reagentlive\new-release
```

Update verifies the new bundle, installs a separate environment and checks
it before selecting it in the workspace. It retains the workspace's profile,
approval, loader and client unless explicit replacements are supplied
(for example `-Profile core` or `-Profile unreal`).
User Lua, `verbs.py`, notes and unrelated MCP entries stay in place.
An install or runtime-check failure leaves the previous selection intact.

The script does not unload or replace a DLL inside a running process.
Restart the target before loading the new DLL; restart/reload the MCP
client to use the new environment. If IDA support is used, rerun the new
bundle's `ida/ida_setup.py --install` and restart IDA (or run `rl.reload()`).

Run `-Action Check` from the new bundle. Once the user has loaded the new
DLL, repeat with `-Live`, optionally `-Pid <target-process-id>`.
Keep old release directories until no active process or configuration
uses them. Automatic deletion is deliberately outside the update command.

To roll back to an older compatible bundle, run `Update` with its directory;
the workspace data remains separate from installed release files.

## Report

Do not describe an update on disk as a live replacement inside the target:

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
