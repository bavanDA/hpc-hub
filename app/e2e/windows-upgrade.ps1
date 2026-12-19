# The Windows update, for real: install the last release (N-1), start it, install this build (N) over it while it
# runs, and check what came back three times (windows/hooks.nsh): a running hpc-hub-backend.exe or VPN tunnel made
# "Error opening file for writing", and the half-done update left the old backend under the new window. Here: the
# installer ends with 0, its log says nothing of HPC Hub's still runs, a lasting VPN copy (vpn\<16 hex>) is left up,
# one running from the install folder is stopped, the installed version and the backend are N, and N starts.
# Usage (CI, .github/workflows/e2e-desktop.yml): windows-upgrade.ps1 -Old <setup.exe> -New <setup.exe> -Expect <N>
param(
  [Parameter(Mandatory)][string]$Old,
  [Parameter(Mandatory)][string]$New,
  [Parameter(Mandatory)][string]$Expect,
  [string]$Out = 'e2e-out'
)
$ErrorActionPreference = 'Stop'
New-Item -ItemType Directory -Force $Out | Out-Null

function Installed {
  $keys = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\*',
          'HKLM:\Software\Microsoft\Windows\CurrentVersion\Uninstall\*',
          'HKLM:\Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\*'
  Get-ItemProperty $keys -ErrorAction SilentlyContinue | Where-Object { $_.DisplayName -eq 'HPC Hub' } |
    Select-Object -First 1
}

function Install([string]$setup) {
  Write-Host "Installing $(Split-Path $setup -Leaf)"
  $p = Start-Process $setup -ArgumentList '/S' -Wait -PassThru
  if ($p.ExitCode -ne 0) { throw "$(Split-Path $setup -Leaf) ended with $($p.ExitCode)" }
}

# HPC Hub's programs that run from the install folder, as the hook sees them (lasting VPN copies left out)
function FromFolder([string]$dir) {
  $d = [IO.Path]::GetFullPath($dir).TrimEnd('\') + '\'
  @(Get-CimInstance Win32_Process | Where-Object {
    $_.ExecutablePath -and $_.ExecutablePath.StartsWith($d, [StringComparison]::OrdinalIgnoreCase) -and
    $_.ExecutablePath -notmatch '\\vpn\\[0-9a-f]{16}\\' })
}

function WaitFor([string]$what, [scriptblock]$check, [int]$seconds = 60) {
  for ($i = 0; $i -lt $seconds * 2; $i++) { if (& $check) { return }; Start-Sleep -Milliseconds 500 }
  throw "Waited $seconds s for $what"
}

# a stand-in for a VPN tunnel: a program that just waits (copies of Windows' own programs need their .mui files)
$sleeper = Join-Path $env:RUNNER_TEMP 'sleeper.exe'
$source = Join-Path $env:RUNNER_TEMP 'sleeper.rs'
Set-Content $source 'fn main() { std::thread::sleep(std::time::Duration::from_secs(900)) }'
rustc -O -o $sleeper $source
if ($LASTEXITCODE -ne 0) { throw 'rustc could not build the stand-in tunnel' }
function Tunnel([string]$folder) {
  New-Item -ItemType Directory -Force $folder | Out-Null
  $exe = Join-Path $folder 'hpc-hub-vpn-tunnel.exe'
  Copy-Item $sleeper $exe
  Start-Process $exe -WindowStyle Hidden -PassThru
}

# 1. N-1, installed and running: its window, the backend it starts, and two VPN tunnels
Install $Old
$was = Installed
if (-not $was) { throw 'N-1 installed, but Windows lists no HPC Hub' }
$dir = if ($was.InstallLocation) { $was.InstallLocation.Trim('"') } else { Join-Path $env:LOCALAPPDATA 'HPC Hub' }
Write-Host "N-1 is $($was.DisplayVersion) in $dir"
$app = Start-Process (Join-Path $dir 'hpc-hub.exe') -PassThru
try {
  WaitFor 'N-1 to start its backend' { FromFolder $dir | Where-Object { $_.Name -like 'hpc-hub-backend*' } }
} catch {
  # no backend from the window (it could not open here): one of its own, kept running by its open input
  Write-Host "::warning::$($_.Exception.Message); starting N-1's backend by itself"
  $psi = [Diagnostics.ProcessStartInfo]::new((Join-Path $dir 'hpc-hub-backend.exe'))
  $psi.RedirectStandardInput = $true
  $psi.UseShellExecute = $false
  $script:held = [Diagnostics.Process]::Start($psi)
  Start-Sleep -Seconds 3
  if ($held.HasExited) { throw "N-1's backend ended at once ($($held.ExitCode))" }
}
$inFolder = Tunnel (Join-Path $dir 'vpn')  # an older version's VPN: the update stops it
$lasting = Tunnel (Join-Path $dir 'vpn\0123456789abcdef')  # a lasting copy (connect/vpn_local.py): left up
$before = FromFolder $dir
Write-Host "Running from the install folder before the update: $(($before | ForEach-Object { $_.Name }) -join ', ')"
if (-not ($before | Where-Object { $_.Name -like 'hpc-hub-backend*' })) { throw "N-1's backend is not running" }

# 2. N over it, while it all runs
$log = Join-Path $env:TEMP 'hpc-hub-update.log'
if (Test-Path $log) { Remove-Item $log }
Install $New
if (-not (Test-Path $log)) { throw "The installer's hook wrote no $log" }
Copy-Item $log $Out
$text = Get-Content $log -Raw
Write-Host "--- $log`n$text---"
if ($text -notmatch 'still running: *\r?\n?$') { throw "The hook left programs running: $text" }

# 3. What the update did
$left = FromFolder $dir
if ($left) { throw "Still running from the install folder: $(($left | ForEach-Object { $_.Name }) -join ', ')" }
if (-not $inFolder.HasExited) { throw 'The VPN tunnel in the install folder is still running' }
if ($lasting.HasExited) { throw 'The update stopped the lasting VPN copy' }
Stop-Process -Id $lasting.Id -Force
$now = Installed
Write-Host "Installed now: $($now.DisplayVersion)"
if ($now.DisplayVersion -ne $Expect) { throw "Windows lists HPC Hub $($now.DisplayVersion), not $Expect" }
$answer = '{"jsonrpc":"2.0","id":1,"method":"app.version"}' | & (Join-Path $dir 'hpc-hub-backend.exe')
Write-Host "The installed backend: $answer"
$version = ($answer | Select-Object -First 1 | ConvertFrom-Json).result
if ($version.version -ne $Expect) { throw "The installed backend is $($version.version), not $Expect" }
if ($version.build -and $version.build -ne $Expect) { throw "The installed backend was built as $($version.build)" }

# 4. N starts: its window stays up and starts N's backend
$app = Start-Process (Join-Path $dir 'hpc-hub.exe') -PassThru
WaitFor "N's backend" { FromFolder $dir | Where-Object { $_.Name -like 'hpc-hub-backend*' } }
Start-Sleep -Seconds 5
if ($app.HasExited) { throw "N's window ended by itself ($($app.ExitCode))" }
$applog = Join-Path $env:APPDATA 'HPC Hub\logs\hpc-hub.log'
if (Test-Path $applog) {
  Copy-Item $applog $Out
  $run = (Get-Content $applog -Raw) -split 'HPC Hub started' | Select-Object -Last 1
  Write-Host "--- the backend's log of this start`n$run---"
  if ($run -match 'Traceback') { throw "N's backend logged an error at start" }
}
FromFolder $dir | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
Write-Host "N-1 $($was.DisplayVersion) to N ${Expect}: the update went through"
