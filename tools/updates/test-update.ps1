<#
  test-update.ps1 - the end-to-end update test every app runs in GitHub Actions before publishing. Kit 1.

  An "old" copy (this very build, told to pretend it's 0.0.1) finds this release on a local stand-in for
  GitHub, downloads and checks it, closes, has apply-update.ps1 swap its App folder, and restarts into the
  new version. Then "<exe> --quit" must close a running copy, and must not open one when none is running.

  The app needs these test hooks (UPDATES.md, "Test hooks"):
    <exe> --selftest-update        pretend to be $env:<PREFIX>_PRETEND_VERSION, read releases from
                                   $env:<PREFIX>_UPDATE_API, download, install with restart args
                                   "--selftest-update-done", exit 0 (2-4 on failure)
    <exe> --selftest-update-done   write "UPDATED <version>" to <data>\logs\update-selftest.txt, exit 0
    <exe> --quit                   ask a running copy to close properly; never open a window

  Use, after the Package step (pwsh):
    ./updates/ci/test-update.ps1 -Package "package\Docket" -Zip "Docket-v$v-windows.zip" -Version $v `
      -Exe "Docket.exe" -Prefix "DOCKET"
  (Each app keeps a copy at tools/updates/test-update.ps1.)
#>
param(
  [Parameter(Mandatory = $true)] [string]$Package,   # the folder that is zipped: <Name> with App\ inside
  [Parameter(Mandatory = $true)] [string]$Zip,       # the release zip
  [Parameter(Mandatory = $true)] [string]$Version,
  [Parameter(Mandatory = $true)] [string]$Exe,       # the program inside App\
  [Parameter(Mandatory = $true)] [string]$Prefix,    # environment variable prefix: DOCKET -> DOCKET_DATA, DOCKET_PRETEND_VERSION...
  [string]$DataVar = '',                             # default <PREFIX>_DATA
  [string]$RootVar = '',                             # default <PREFIX>_ROOT
  [string]$QuitArg = '--quit',                       # '' if the app has no --quit
  [int]$Port = 8765
)

$ErrorActionPreference = 'Stop'
if ($DataVar -eq '') { $DataVar = "$($Prefix)_DATA" }
if ($RootVar -eq '') { $RootVar = "$($Prefix)_ROOT" }
$t = Join-Path $env:RUNNER_TEMP "update-test"
if (Test-Path $t) { Remove-Item $t -Recurse -Force }
$srv = Join-Path $t "srv"
New-Item -ItemType Directory -Force -Path $srv | Out-Null
$name = Split-Path -Leaf $Package
Copy-Item -Recurse $Package (Join-Path $t $name)
$app = Join-Path $t "$name\App"
Set-Content (Join-Path $app "old-copy.txt") "this file is only in the old copy"
Copy-Item $Zip $srv
$zipName = Split-Path -Leaf $Zip
$hash = (Get-FileHash $Zip -Algorithm SHA256).Hash.ToLower()
$size = (Get-Item $Zip).Length
$rel = @{ tag_name = "v$Version"; html_url = "http://127.0.0.1:$Port/"; body = "test"; assets = @(@{ name = $zipName; size = $size; digest = "sha256:$hash"; browser_download_url = "http://127.0.0.1:$Port/$zipName" }) }
[IO.File]::WriteAllText((Join-Path $srv "release.json"), ($rel | ConvertTo-Json -Depth 5))
$server = Start-Process python -ArgumentList "-m", "http.server", "$Port", "--bind", "127.0.0.1" -WorkingDirectory $srv -PassThru -WindowStyle Hidden
# Wait until the stand-in for GitHub answers (it can take a while to start on a busy runner).
$up = $false
for ($i = 0; $i -lt 60 -and -not $up; $i++) { try { Invoke-WebRequest "http://127.0.0.1:$Port/release.json" -UseBasicParsing -TimeoutSec 2 | Out-Null; $up = $true } catch { Start-Sleep 1 } }
if (-not $up) { Write-Host "FAIL  the local stand-in for GitHub didn't start"; exit 1 }

$data = Join-Path $t "data"
Set-Item "Env:$DataVar" $data
Set-Item "Env:$RootVar" (Join-Path $t "root")
Set-Item "Env:$($Prefix)_PRETEND_VERSION" "0.0.1"
Set-Item "Env:$($Prefix)_UPDATE_API" "http://127.0.0.1:$Port/release.json"

$fail = $false
function Check($ok, $what) { if ($ok) { Write-Host "OK    $what" } else { Write-Host "FAIL  $what"; $script:fail = $true } }

$p = Start-Process (Join-Path $app $Exe) -ArgumentList "--selftest-update" -PassThru
if (-not $p.WaitForExit(180000)) { $p.Kill(); Write-Host "The old copy didn't finish downloading" }
Check ($p.ExitCode -eq 0) "the old copy downloaded, checked and started the install (exit $($p.ExitCode))"
$result = Join-Path $t "$name\.update\result.json"
$deadline = (Get-Date).AddSeconds(120)
while (-not (Test-Path $result) -and (Get-Date) -lt $deadline) { Start-Sleep 2 }
Check (Test-Path $result) "apply-update.ps1 wrote its result"
if (Test-Path $result) { $r = Get-Content $result -Raw | ConvertFrom-Json; Write-Host "Result: $($r | ConvertTo-Json -Compress)"; Check ($r.ok -eq $true) "the update succeeded" }
Check (-not (Test-Path (Join-Path $app "old-copy.txt"))) "the App folder was replaced"
Check (((Get-Content (Join-Path $app "app-info.json") -Raw | ConvertFrom-Json).version) -eq $Version) "the App folder holds $Version"
$done = Join-Path $data "logs\update-selftest.txt"
Check ((Test-Path $done) -and ((Get-Content $done -Raw) -match "UPDATED $([regex]::Escape($Version))")) "the new version started after the swap"
Check (-not (Test-Path (Join-Path $t "$name\App.old"))) "the old copy was tidied away"
Write-Host "--- update.log"; Get-Content (Join-Path $t "$name\.update\update.log") -ErrorAction SilentlyContinue
Get-ChildItem (Join-Path $data "logs") -File -ErrorAction SilentlyContinue | ForEach-Object { Write-Host "--- $($_.Name)"; Get-Content $_.FullName | Select-String "update|Update" | Select-Object -Last 15 }
Stop-Process -Id $server.Id -ErrorAction SilentlyContinue

if ($QuitArg -ne '') {
  Remove-Item "Env:$($Prefix)_PRETEND_VERSION", "Env:$($Prefix)_UPDATE_API"
  Set-Item "Env:$DataVar" (Join-Path $t "data-quit")
  $run = Start-Process (Join-Path $app $Exe) -PassThru
  Start-Sleep 12
  Check (-not $run.HasExited) "the app started normally"
  $q = Start-Process (Join-Path $app $Exe) -ArgumentList $QuitArg -PassThru
  Check ($q.WaitForExit(20000)) "$Exe $QuitArg returned"
  Check ($run.WaitForExit(30000)) "the running app closed when asked"
  if (-not $run.HasExited) { $run.Kill() }
  $q2 = Start-Process (Join-Path $app $Exe) -ArgumentList $QuitArg -PassThru
  Check ($q2.WaitForExit(20000)) "$QuitArg with nothing running exits by itself"
}
if ($fail) { exit 1 }
