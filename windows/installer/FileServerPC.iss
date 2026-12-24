#ifndef AppVersion
  #define AppVersion "1.0.0"
#endif

#define AppName "File Server PC"
#define AppExe "FileServerPC.exe"
#define FirewallRuleName "File Server PC Receiver"

[Setup]
AppId={{8B4E6B2D-6F6A-4F3A-9C1A-2D8E5B7C4A91}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher=Caliph93
DefaultDirName={autopf}\FileServerPC
DefaultGroupName={#AppName}
DisableDirPage=yes
DisableProgramGroupPage=yes
PrivilegesRequired=admin
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
OutputDir=..\dist-installer
OutputBaseFilename=FileServerPC-Setup-{#AppVersion}
SetupIconFile=..\assets\app.ico
UninstallDisplayIcon={app}\{#AppExe}
UninstallDisplayName={#AppName}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
CloseApplications=yes
RestartApplications=no
SetupLogging=yes
ChangesEnvironment=no

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Files]
Source: "..\dist\FileServerPC\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{userappdata}\Microsoft\Windows\SendTo\Send to Phone"; Filename: "{app}\{#AppExe}"; Parameters: "--send"; WorkingDir: "{app}"; IconFilename: "{app}\{#AppExe}"; Comment: "Send files to the File Server app on your phone"

[Registry]
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "FileServerPC"; ValueData: """{app}\{#AppExe}"" --background"; Flags: uninsdeletevalue

[Run]
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall add rule name=""{#FirewallRuleName}"" dir=in action=allow program=""{app}\{#AppExe}"" protocol=tcp localport=8765 remoteip=localsubnet profile=any enable=yes"; Flags: runhidden; StatusMsg: "Configuring Windows Firewall..."
Filename: "{app}\{#AppExe}"; Parameters: "--background"; WorkingDir: "{app}"; Flags: nowait runhidden runasoriginaluser; StatusMsg: "Starting File Server receiver..."

[UninstallRun]
Filename: "{sys}\taskkill.exe"; Parameters: "/F /IM {#AppExe}"; Flags: runhidden; RunOnceId: "StopReceiver"
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall delete rule name=""{#FirewallRuleName}"""; Flags: runhidden; RunOnceId: "RemoveFirewallRule"

[Code]
function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  ResultCode: Integer;
begin
  Exec(
    'powershell.exe',
    '-NoProfile -ExecutionPolicy Bypass -Command "Get-CimInstance Win32_Process | Where-Object { ($_.Name -eq ''FileServerPC.exe'') -or (($_.Name -eq ''python.exe'' -or $_.Name -eq ''pythonw.exe'') -and ($_.CommandLine -match ''pc ba srt\.py'')) } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"',
    '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  Exec(
    '{sys}\netsh.exe',
    'advfirewall firewall delete rule name="{#FirewallRuleName}"',
    '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  Result := '';
end;
