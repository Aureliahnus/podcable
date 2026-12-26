; Installs for the current user only. Only the driver behind the HomePod output asks for an administrator.
[Setup]
AppId=Podcable
AppName=Podcable
AppVersion={#Version}
AppPublisher=Podcable contributors
AppPublisherURL=https://github.com/dannypaws222-hue/podcable
VersionInfoVersion={#Version}
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
DefaultDirName={localappdata}\Programs\Podcable
DisableProgramGroupPage=yes
DisableDirPage=yes
WizardStyle=modern
SetupIconFile=..\podcable\icon.ico
UninstallDisplayIcon={app}\Podcable.exe
OutputDir=..\dist
OutputBaseFilename=Podcable-Setup

; An update must not leave modules of the old version behind.
[InstallDelete]
Type: filesandordirs; Name: "{app}\_internal"

[Tasks]
Name: output; Description: "Add ""HomePod"" to the Windows sound outputs"; GroupDescription: "This installs VB-CABLE (www.vb-cable.com), a driver by VB-Audio. It is donationware: if you find it useful, all participations are welcome. Windows asks for an administrator."; Check: not HasDriver
Name: existing; Description: "Use my VB-CABLE as the ""HomePod"" sound output"; GroupDescription: "VB-CABLE is already on this PC. Podcable would rename it and show it only while a HomePod is connected, so leave this off if you use it for something else."; Flags: unchecked; Check: HasDriver and not IsOurs

[Files]
Source: "..\dist\Podcable\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion
Source: "..\build\vbcable\*"; DestDir: "{tmp}\vbcable"; Tasks: output; Flags: deleteafterinstall

[Icons]
Name: "{autoprograms}\Podcable"; Filename: "{app}\Podcable.exe"; AppUserModelID: "Podcable"; Comment: "Play this PC on your HomePod"

; Written by the app's "Start with Windows" switch; the uninstaller takes it away.
[Registry]
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: none; ValueName: "Podcable"; Flags: uninsdeletevalue

[Run]
Filename: "{app}\Podcable.exe"; Description: "Open Podcable"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
Type: filesandordirs; Name: "{app}\data"
Type: files; Name: "{app}\homepod-output"

[Code]
procedure StopApp();
var
  Code: Integer;
begin
  if Exec(ExpandConstant('{sys}\taskkill.exe'), '/f /t /im Podcable.exe', '', SW_HIDE, ewWaitUntilTerminated, Code) and (Code = 0) then
    Sleep(2000);  // its web view lets go of its files a moment later
end;

function HasDriver(): Boolean;
begin
  Result := RegKeyExists(HKLM64, 'SYSTEM\CurrentControlSet\Services\VBAudioVACMME');
end;

// The app reads this file too: output.py renames and hides the driver's devices only when it is there.
function Mark(): String;
begin
  Result := ExpandConstant('{localappdata}\Programs\Podcable\homepod-output');
end;

function IsOurs(): Boolean;
begin
  Result := FileExists(Mark());
end;

procedure CurStepChanged(Step: TSetupStep);
var
  Code: Integer;
begin
  if Step <> ssPostInstall then
    exit;
  if WizardIsTaskSelected('output') then begin
    if ShellExec('runas', ExpandConstant('{tmp}\vbcable\VBCABLE_Setup_x64.exe'), '-i -h', '', SW_SHOWNORMAL, ewWaitUntilTerminated, Code) and HasDriver() then
      SaveStringToFile(Mark(), 'installed', False)
    else
      SuppressibleMsgBox('The HomePod output was not added. Podcable works without it and plays your normal Windows output. Run this installer again to add it.', mbInformation, MB_OK, IDOK);
  end else if WizardIsTaskSelected('existing') then
    SaveStringToFile(Mark(), 'existing', False);
  // Windows switches to a new output at once; this takes it back until a HomePod is connected.
  if IsOurs() then
    Exec(ExpandConstant('{app}\Podcable.exe'), '--output hide', '', SW_HIDE, ewWaitUntilTerminated, Code);
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  StopApp();
  Result := '';
end;

procedure CurUninstallStepChanged(Step: TUninstallStep);
var
  Code: Integer;
  Origin: AnsiString;
begin
  if Step <> usUninstall then
    exit;
  StopApp();
  if LoadStringFromFile(Mark(), Origin) then begin
    Exec(ExpandConstant('{app}\Podcable.exe'), '--output release', '', SW_HIDE, ewWaitUntilTerminated, Code);
    if Origin = 'installed' then
      ShellExec('runas', ExpandConstant('{commonpf64}\VB\CABLE\VBCABLE_Setup_x64.exe'), '-u -h', '', SW_SHOWNORMAL, ewWaitUntilTerminated, Code);
  end;
end;
