# msedgedriver for the WebView2 runtime this machine has (it must match: the runner's preinstalled one follows the
# Edge browser, which can be a version ahead or behind). Its path goes to MSEDGEDRIVER in $GITHUB_ENV (and is
# printed). Usage: edgedriver.ps1 <folder to download to>
param([Parameter(Mandatory)][string]$Dir)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'

function Use([string]$path) {
  Write-Host "msedgedriver: $path"
  if ($env:GITHUB_ENV) { "MSEDGEDRIVER=$path" | Add-Content $env:GITHUB_ENV }
  exit 0
}

$client = '{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}'  # the WebView2 runtime's id in EdgeUpdate
$keys = "HKLM:\SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\$client",
        "HKLM:\SOFTWARE\Microsoft\EdgeUpdate\Clients\$client", "HKCU:\SOFTWARE\Microsoft\EdgeUpdate\Clients\$client"
$runtime = $keys | ForEach-Object { (Get-ItemProperty $_ -ErrorAction SilentlyContinue).pv } | Where-Object { $_ } |
  Select-Object -First 1
if (-not $runtime) { throw 'No WebView2 runtime found in the registry' }
Write-Host "WebView2 runtime $runtime"
$major = $runtime.Split('.')[0]

# the runner's own driver, when it is for the same major version already
$have = Get-Command msedgedriver.exe -ErrorAction SilentlyContinue
if ($env:EDGEWEBDRIVER) {
  $have = Get-Item (Join-Path $env:EDGEWEBDRIVER 'msedgedriver.exe') -ErrorAction SilentlyContinue
}
if ($have) {
  $path = if ($have.Source) { $have.Source } else { $have.FullName }
  $v = (& $path --version) -replace '^\D*([\d.]+).*$', '$1'
  Write-Host "The runner has msedgedriver $v"
  if ($v.Split('.')[0] -eq $major) { Use $path }
}

New-Item -ItemType Directory -Force $Dir | Out-Null
$zip = Join-Path $Dir 'edgedriver.zip'
$base = 'https://msedgedriver.microsoft.com'
try {
  Invoke-WebRequest "$base/$runtime/edgedriver_win64.zip" -OutFile $zip -UseBasicParsing
} catch {
  # no driver of that exact build: the newest one for its major version
  $raw = (Invoke-WebRequest "$base/LATEST_RELEASE_$major" -UseBasicParsing).RawContentStream.ToArray()
  $latest = [Text.Encoding]::Unicode.GetString($raw).Trim([char]0xFEFF, ' ', "`r", "`n", [char]0)
  if ($latest -notmatch '^\d+(\.\d+)+$') { $latest = [Text.Encoding]::UTF8.GetString($raw).Trim() }
  Write-Host "No driver $runtime; taking $latest"
  Invoke-WebRequest "$base/$latest/edgedriver_win64.zip" -OutFile $zip -UseBasicParsing
}
Expand-Archive $zip -DestinationPath $Dir -Force
$path = Join-Path $Dir 'msedgedriver.exe'
Write-Host "Downloaded $((& $path --version))"
Use $path
