[CmdletBinding()]
param(
    [ValidateSet('Setup', 'Check', 'Update')]
    [string]$Action = 'Setup',
    [string]$Project = '.',
    [string]$ReleaseDir,
    [ValidateSet('core', 'unreal')]
    [string]$Profile,
    [ValidateSet('claude-code', 'cursor', 'copilot', 'manual')]
    [string]$Client,
    [ValidateSet('read-only', 'auto', 'bypass')]
    [string]$Approval,
    [string]$Loader,
    [string]$Python,
    [switch]$Live,
    [Alias('Pid')]
    [ValidateRange(1, 2147483647)]
    [int]$TargetPid
)

$ErrorActionPreference = 'Stop'
$bootstrap = Join-Path $PSScriptRoot 'python/reagentlive/setup.py'
$command = $Action.ToLowerInvariant()
$options = @('-I', $bootstrap, $command, '--project', $Project)
foreach ($name in @('ReleaseDir', 'Profile', 'Client', 'Approval', 'Loader')) {
    if ($PSBoundParameters.ContainsKey($name)) {
        $flag = if ($name -eq 'ReleaseDir') { '--release-dir' } else { '--' + $name.ToLowerInvariant() }
        $options += @($flag, $PSBoundParameters[$name])
    }
}
if ($Action -eq 'Setup' -and -not $ReleaseDir -and (Test-Path -LiteralPath (Join-Path $PSScriptRoot 'release.json'))) {
    $options += @('--release-dir', $PSScriptRoot)
}
if ($Live) { $options += '--live' }
if ($TargetPid) { $options += @('--pid', $TargetPid) }

$probe = "import sys,sysconfig;raise SystemExit(sys.version_info<(3,11) or sysconfig.get_platform()!='win-amd64')"
$launchers = if ($Python) { @($Python) } else { @('py', 'python') }
foreach ($launcher in $launchers) {
    $application = Get-Command -Name $launcher -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if (-not $application) { continue }
    $launcherArgs = @()
    if (-not $Python -and $launcher -eq 'py') { $launcherArgs += '-3' }
    & $application.Source @launcherArgs -I -c $probe 2>$null
    if ($LASTEXITCODE -ne 0) { continue }
    & $application.Source @launcherArgs @options
    exit $LASTEXITCODE
}

'{"ok":false,"error":"Windows x64 Python 3.11 or newer is required. Specify its executable with -Python."}'
exit 1
