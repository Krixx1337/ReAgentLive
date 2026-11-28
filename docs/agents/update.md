# Update a prebuilt installation

Instructions an AI agent follows to select a new release for an existing
ReAgentLive workspace while preserving its notes and scripts.

## 1. Prepare the release

Read the workspace's `reagentlive.json`. Download and extract the selected
matched release into a new directory. Keep the old bundle intact while
the old agent, MCP process or IDA session may still use it.

Review the new release's breaking changes. Do not mix the new DLL with an
old wheel or helper. The [setup procedure](setup.md) describes prerequisites
and client-specific steps.

## 2. Update the workspace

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
bundle's `ida/ida_setup.py --install` and restart IDA before using it.

## 3. Verify

Run `-Action Check` from the new bundle. Once the user has loaded the new
DLL, repeat with `-Live`, optionally `-Pid <target-process-id>`.
Keep old release directories until no active process or configuration
uses them. Automatic deletion is deliberately outside the update command.

To select an older compatible bundle again, run Update with its directory;
the workspace data remains separate from installed release files.

## Report

Report the old and new versions, completed checks and remaining target,
MCP or IDA restart steps. Do not describe an update on disk as a live
replacement inside the target.
