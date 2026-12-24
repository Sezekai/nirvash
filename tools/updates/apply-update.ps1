<#
  apply-update.ps1 - puts a downloaded version of an app in place of the old one.
  Shared by all of Sezekai's apps (app-standards/updates/UPDATES.md). Kit version 1.

  The app (or Tether) has already downloaded the release, checked it and unzipped it to
  <AppParent>\.update\App. It copies this script out of that folder to <AppParent>\.update\
  and runs it with Windows PowerShell 5.1:

    powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -WindowStyle Hidden -File
      "<AppParent>\.update\apply-update.ps1" -Target "<AppParent>\App" -Staged "<AppParent>\.update\App"
      -WaitPid "1234,5678" -Start "Docket.exe" -Result "<AppParent>\.update\result.json"

  Steps:
    1. Wait until the app has closed: the -WaitPid processes, every process running from the App
       folder (helpers, a second window...) and any named in -ProcessNames. Nothing is changed if
       they don't close in time.
    2. Rename App to App.old (a rename on the same drive, so it's instant), then the new folder to App.
       If that fails, App.old is renamed back, so the old version is never lost.
    3. Start the new version (if -Start was given). If it quits with an error within 15 seconds, the
       old version is put back and started instead.
    4. Remove App.old, and write the result for the app (or Tether) to read.

  Keep this file plain ASCII and Windows PowerShell 5.1 compatible (no ?? or ternaries).
#>
param(
  [Parameter(Mandatory = $true)] [string]$Target,
  [Parameter(Mandatory = $true)] [string]$Staged,
  [string]$WaitPid = '',
  [string]$ProcessNames = '',
  [string]$Start = '',
  [string]$StartArgs = '',
  [string]$Result = '',
  [int]$WaitSeconds = 90,
  [int]$CheckSeconds = 15
)

$ErrorActionPreference = 'Stop'
# Process ids to wait for: one or more, separated by commas (-File can't pass a PowerShell array).
$WaitIds = @($WaitPid -split '[,; ]+' | Where-Object { $_ -match '^\d+$' } | ForEach-Object { [int]$_ })
# Program names to wait for wherever they run from (Electron portable apps run from a temporary folder),
# without ".exe", separated by commas. app-info.json "processNames".
$WaitNames = @($ProcessNames -split '[,;]+' | ForEach-Object { $_.Trim() -replace '\.exe$', '' } | Where-Object { $_ -ne '' })
$KitVersion = 1
$Target = [IO.Path]::GetFullPath($Target).TrimEnd('\', '/')
$Staged = [IO.Path]::GetFullPath($Staged).TrimEnd('\', '/')
$Old = $Target + '.old'
$Work = Split-Path -Parent $Staged
if ($Result -eq '') { $Result = Join-Path $Work 'result.json' }
$LogFile = Join-Path $Work 'update.log'

function Say([string]$text) {
  $line = (Get-Date).ToString('yyyy-MM-dd HH:mm:ss') + '  ' + $text
  try { [IO.File]::AppendAllText($LogFile, $line + [Environment]::NewLine) } catch { }
}

function Read-Version([string]$folder) {
  try {
    $f = Join-Path $folder 'app-info.json'
    if (Test-Path -LiteralPath $f) { return [string]((Get-Content -LiteralPath $f -Raw | ConvertFrom-Json).version) }
  } catch { }
  return ''
}

$From = Read-Version $Target
$To = Read-Version $Staged

function Finish([bool]$ok, [string]$step, [string]$message) {
  $o = [ordered]@{
    ok = $ok; step = $step; message = $message; from = $From; to = $To
    time = (Get-Date).ToUniversalTime().ToString('o'); kit = $KitVersion
  }
  # Written without a byte-order mark, so every language's JSON reader accepts it.
  try { [IO.File]::WriteAllText($Result, ($o | ConvertTo-Json -Compress)) } catch { }
  Say ($(if ($ok) { 'Done: ' } else { 'Failed at ' + $step + ': ' }) + $message)
  if ($ok) { exit 0 } else { exit 1 }
}

function Running-From([string]$folder) {
  $prefix = $folder + '\'
  $alt = $folder + '/'
  $found = @()
  foreach ($p in (Get-Process -ErrorAction SilentlyContinue)) {
    $path = $null
    try { $path = $p.Path } catch { }
    if ($path -and ($path.StartsWith($prefix, [StringComparison]::OrdinalIgnoreCase) -or $path.StartsWith($alt, [StringComparison]::OrdinalIgnoreCase))) {
      if ($p.Id -ne $PID) { $found += $p }
    }
    elseif ($WaitNames -contains $p.ProcessName -and $p.Id -ne $PID) { $found += $p }
  }
  return ,$found
}

# Retries a rename for a few seconds: antivirus and the search indexer can hold files briefly.
function Move-Retry([string]$from, [string]$to, [int]$seconds) {
  $until = (Get-Date).AddSeconds($seconds)
  while ($true) {
    try { Move-Item -LiteralPath $from -Destination $to -Force; return $true }
    catch {
      if ((Get-Date) -gt $until) { Say ('Could not move ' + $from + ': ' + $_.Exception.Message); return $false }
      Start-Sleep -Milliseconds 500
    }
  }
}

# Any error the script didn't expect is written to the log and the result (nobody sees its console).
trap {
  Say ('Unexpected error: ' + $_.Exception.Message + ' (line ' + $_.InvocationInfo.ScriptLineNumber + ')')
  Finish $false 'error' ('The update stopped with an error: ' + $_.Exception.Message + ' See update.log beside the App folder.')
}

Say ('Update ' + $From + ' -> ' + $To + ' in ' + $Target + ' (kit ' + $KitVersion + ')')

if (-not (Test-Path -LiteralPath $Staged -PathType Container)) { Finish $false 'checking' ('The new version was not found at ' + $Staged + '. Nothing was changed.') }
if ($Start -ne '' -and -not (Test-Path -LiteralPath (Join-Path $Staged $Start))) { Finish $false 'checking' ($Start + ' is missing from the new version. Nothing was changed.') }
if (-not (Test-Path -LiteralPath $Target -PathType Container)) { Finish $false 'checking' ('The app folder ' + $Target + ' was not found. Nothing was changed.') }

# ---- 1. Wait for the app to close ----
$until = (Get-Date).AddSeconds($WaitSeconds)
while ($true) {
  $alive = @()
  foreach ($id in $WaitIds) { if (Get-Process -Id $id -ErrorAction SilentlyContinue) { $alive += $id } }
  $others = Running-From $Target
  if ($alive.Count -eq 0 -and $others.Count -eq 0) { break }
  if ((Get-Date) -gt $until) {
    $names = @($others | ForEach-Object { $_.ProcessName } | Select-Object -Unique)
    if ($names.Count -eq 0) { $names = @('the app') }
    Finish $false 'waiting' (($names -join ', ') + ' did not close, so the update was not applied. Nothing was changed.')
  }
  Start-Sleep -Milliseconds 400
}
Say 'The app has closed.'

# ---- 2. Swap the folders ----
if (Test-Path -LiteralPath $Old) {
  try { Remove-Item -LiteralPath $Old -Recurse -Force } catch { $Old = $Target + '.old-' + (Get-Date).ToString('yyyyMMddHHmmss') }
}
if (-not (Move-Retry $Target $Old 20)) { Finish $false 'swapping' 'The app folder is in use by another program (File Explorer, a terminal or antivirus), so the update was not applied. Nothing was changed.' }
if (-not (Move-Retry $Staged $Target 20)) {
  if (Move-Retry $Old $Target 30) { Finish $false 'swapping' 'The new version could not be put in place, so the old one was kept. Nothing was changed.' }
  Finish $false 'swapping' ('The new version could not be put in place and the old one could not be moved back. It is at ' + $Old + ': rename it to ' + (Split-Path -Leaf $Target) + '.')
}
Say 'Swapped the folders.'

# ---- 3. Start the new version ----
# Variables a one-file PyInstaller app sets for itself must not reach the new copy, or it would reuse
# the old copy's temporary folder (Media Toolbox 2.4.3).
foreach ($v in @(Get-ChildItem Env: | Where-Object { $_.Name -like '_PYI*' -or $_.Name -like '_MEI*' -or $_.Name -eq '_PYI_APPLICATION_HOME_DIR' })) {
  Remove-Item -LiteralPath ('Env:' + $v.Name) -ErrorAction SilentlyContinue
}
$env:PYINSTALLER_RESET_ENVIRONMENT = '1'

function Start-App([string]$folder) {
  $exe = Join-Path $folder $Start
  if ($StartArgs -ne '') { return Start-Process -FilePath $exe -ArgumentList $StartArgs -WorkingDirectory $folder -PassThru }
  return Start-Process -FilePath $exe -WorkingDirectory $folder -PassThru
}

if ($Start -ne '') {
  $proc = $null
  try { $proc = Start-App $Target } catch { Say ('Could not start the new version: ' + $_.Exception.Message) }
  $bad = $false
  if ($proc -eq $null) { $bad = $true }
  elseif ($proc.WaitForExit($CheckSeconds * 1000) -and $proc.ExitCode -ne 0) { $bad = $true; Say ('The new version quit with code ' + $proc.ExitCode) }
  if ($bad) {
    # Put the old version back and start it.
    $broken = $Target + '.failed'
    if (Test-Path -LiteralPath $broken) { try { Remove-Item -LiteralPath $broken -Recurse -Force } catch { } }
    if ((Move-Retry $Target $broken 20) -and (Move-Retry $Old $Target 20)) {
      try { Start-App $Target | Out-Null } catch { }
      Finish $false 'starting' ('Version ' + $To + ' did not start, so ' + $From + ' was put back.')
    }
    Finish $false 'starting' ('Version ' + $To + ' did not start, and the old version could not be put back. It is at ' + $Old + '.')
  }
  Say 'The new version started.'
}

# ---- 4. Tidy up ----
try { Remove-Item -LiteralPath $Old -Recurse -Force } catch { Say ('Left ' + $Old + ' (it is removed next time).') }
Finish $true 'done' ('Updated to ' + $To + '.')
