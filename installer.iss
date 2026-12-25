[Setup]
AppId={{B9E4F2C3-5D6E-4F7A-8B2C-3D4E5F6A7B8C}
AppName=K-See Studio
AppVersion=1.0.0
AppPublisher=kiktmog-cloud
DefaultDirName={autopf}\KSeeStudio
DefaultGroupName=K-See Studio
AllowNoIcons=yes
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
OutputDir=release
OutputBaseFilename=KSeeStudio_Setup
SetupIconFile=app_icon.ico
UninstallDisplayIcon={app}\KSeeStudio.exe
Compression=lzma2
SolidCompression=yes
WizardStyle=modern

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[Files]
Source: "dist\KSeeStudio\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\K-See Studio"; Filename: "{app}\KSeeStudio.exe"
Name: "{group}\{cm:UninstallProgram,K-See Studio}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\K-See Studio"; Filename: "{app}\KSeeStudio.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\KSeeStudio.exe"; Description: "{cm:LaunchProgram,K-See Studio}"; Flags: nowait postinstall skipifsilent
