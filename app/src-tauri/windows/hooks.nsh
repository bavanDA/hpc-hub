; HPC Hub's installer hooks (tauri.conf.json bundle.windows.nsis.installerHooks).
;
; Before any file is copied: stop HPC Hub's own programs that still run from the install folder. The installer
; checks only for the app's window; hpc-hub-backend.exe (its second process, its ssh bridges) and the VPN's
; openconnect.exe can outlive it, and Windows can't replace a running .exe. The installer then said "Error opening
; file for writing: ...\hpc-hub-backend.exe", and Ignore left the old backend next to the new app (2026-11-23: a
; quick fix then wouldn't install, "a file it shouldn't: fix.json"). Only programs whose file is in $INSTDIR are
; stopped (another copy of HPC Hub elsewhere is left alone); the folder goes through the environment, so a quote in
; it can't change the command. Win32_Process gives every process's path to a 32-bit installer too.
; HPC Hub's own VPN (hpc-hub-vpn-tunnel.exe, beside its openconnect.exe) stays up when HPC Hub closes, so an update
; met it running: "Error opening file for writing: ...\vpn\hpc-hub-vpn-tunnel.exe", and the half-done update left
; the old backend under the new window (2026-12-03: "No method workspace.read"). Since 2026-12-06 the VPN runs from a
; copy in %LOCALAPPDATA%\HPC Hub\vpn (hpc_hub/connect/vpn_local.py lasting), so an update leaves it up; an older
; version's VPN still running from here is stopped as before.
; A list of names kept missing one (the same tester's next updates still left the old backend), so every program whose
; file is in $INSTDIR is stopped, whatever its name, and stopped again until none is left (up to 20 s: one that was
; just ending, or started again meanwhile). What ran there and what still runs goes to %TEMP%\hpc-hub-update.log,
; which a problem report includes (hpc_hub/api/methods/report.py). The command stays under NSIS's 1024-character
; string limit (tests/packaging/test_installer_hooks.py).
!macro NSIS_HOOK_PREINSTALL
  Push $0
  System::Call 'Kernel32::SetEnvironmentVariable(t "HPCHUB_INSTDIR", t "$INSTDIR")i.r0'
  nsExec::Exec `"$SYSDIR\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -NonInteractive -ExecutionPolicy Bypass -Command "$$d=[IO.Path]::GetFullPath($$env:HPCHUB_INSTDIR).TrimEnd('\')+'\';$$l=Join-Path $$env:TEMP 'hpc-hub-update.log';$$m={@(Get-CimInstance Win32_Process|?{$$_.ExecutablePath -and $$_.ProcessId -ne $$PID -and $$_.ExecutablePath.StartsWith($$d,[StringComparison]::OrdinalIgnoreCase) -and $$_.ExecutablePath -notmatch '\\vpn\\[0-9a-f]{16}\\'})};$$n={($$args[0]|%{$$_.Name+' '+$$_.ProcessId})-join ', '};$$p=&$$m;Set-Content $$l -Encoding UTF8 ((Get-Date -f s)+' into '+$$d+' running: '+(&$$n $$p));for($$i=0;$$p -and $$i -lt 40;$$i++){$$p|%{Stop-Process -Id $$_.ProcessId -Force -EA 0};sleep -m 500;$$p=&$$m};Add-Content $$l -Encoding UTF8 ((Get-Date -f s)+' still running: '+(&$$n $$p))"`
  Pop $0
  Pop $0
!macroend

; After the files are in place: Windows keeps the old icon for HPC Hub's shortcuts and taskbar pin in its icon cache
; after an update (2026-12-01, the owner: "the icon in Windows still shows the previous one", after the five-petal
; logo). Tell the shell icons changed (SHCNE_ASSOCCHANGED), and refresh the cache as Windows 10 and 11 do
; (ie4uinit -show); either one failing changes nothing else.
!macro NSIS_HOOK_POSTINSTALL
  Push $0
  System::Call 'shell32::SHChangeNotify(i 0x08000000, i 0, p 0, p 0)'
  nsExec::Exec `"$SYSDIR\ie4uinit.exe" -show`
  Pop $0
  Pop $0
!macroend

; Uninstalling HPC Hub removes its VPN helper too (2026-12-05, the owner: "it should remove the vpn helper"): the
; helper is a Windows service HPC Hub installed the first time the VPN connected, in Program Files\HPC Hub VPN
; (app/vpn-helper, docs/design/vpn-helper.md), and it stayed running after the app was gone. Windows' own programs
; remove it, as admin: cmd.exe stops and deletes the service with sc.exe and removes the folder (again for up to
; 30 s, while the stopped service's files are still in use), and any HPC Hub VPN setup.<run> folder of a setup
; that was stopped before it removed its own, which can be there without the helper: by a name of that length, and only
; an empty one or one holding a setup's files (rd removes a link itself, never what it leads to). Nothing from the app's folder runs as admin: on a
; per-user install that folder is one any program running as you can change. The prompt names "Windows Command
; Processor" from Microsoft Windows; saying no leaves the helper and uninstalls the rest. /d: no AutoRun commands.
; An update never runs this: the installer skips the old uninstaller in update mode, and $UpdateMode is checked too.
; HPC Hub Test (a test build of a branch) leaves it: the helper is the installed HPC Hub's.
!macro NSIS_HOOK_PREUNINSTALL
  !if "${PRODUCTNAME}" != "HPC Hub Test"
  ${If} $UpdateMode <> 1
  ${If} ${FileExists} "$PROGRAMFILES64\HPC Hub VPN\hpc-hub-vpn-helper.exe"
  ${OrIf} ${FileExists} "$PROGRAMFILES64\HPC Hub VPN setup.*"
    ClearErrors
    ExecShellWait "runas" "$SYSDIR\cmd.exe" `/d /v:off /s /c ""$SYSDIR\sc.exe" stop HpcHubVpn >nul & "$SYSDIR\sc.exe" delete HpcHubVpn >nul & (for /d %d in ("$PROGRAMFILES64\HPC Hub VPN setup.????????????????") do @(rd "%d" 2>nul & for %f in (hpc-hub-vpn-helper.exe sha256.txt) do @if exist "%d\%f" rd /s /q "%d" 2>nul)) & for /l %i in (1,1,30) do @if exist "$PROGRAMFILES64\HPC Hub VPN" (rd /s /q "$PROGRAMFILES64\HPC Hub VPN" 2>nul & if exist "$PROGRAMFILES64\HPC Hub VPN" "$SYSDIR\ping.exe" -n 2 127.0.0.1 >nul)"` SW_HIDE
    ClearErrors
  ${EndIf}
  ${EndIf}
  !endif
!macroend
