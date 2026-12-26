; Installs for the current user only, so no administrator rights are needed.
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

[Files]
Source: "..\dist\Podcable\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion

[Icons]
Name: "{autoprograms}\Podcable"; Filename: "{app}\Podcable.exe"; AppUserModelID: "Podcable"; Comment: "Play this PC on your HomePod"

; Written by the app's "Start with Windows" switch; the uninstaller takes it away.
[Registry]
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: none; ValueName: "Podcable"; Flags: uninsdeletevalue

[Run]
Filename: "{app}\Podcable.exe"; Description: "Open Podcable"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
Type: filesandordirs; Name: "{app}\data"

[Code]
procedure StopApp();
var
  Code: Integer;
begin
  if Exec(ExpandConstant('{sys}\taskkill.exe'), '/f /t /im Podcable.exe', '', SW_HIDE, ewWaitUntilTerminated, Code) and (Code = 0) then
    Sleep(2000);  // its web view lets go of its files a moment later
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  StopApp();
  Result := '';
end;

procedure CurUninstallStepChanged(Step: TUninstallStep);
begin
  if Step = usUninstall then
    StopApp();
end;
