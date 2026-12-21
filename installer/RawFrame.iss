#define AppName "RawFrame"
#define AppVersion "2.5.1"
#define AppPublisher "Raw Signal"
#define AppURL "https://github.com/raw-signal-hq/rawframe"

[Setup]
AppId={{8F5E3A21-6B4C-4F92-9B18-4D9A72E8B210}
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher={#AppPublisher}
AppPublisherURL={#AppURL}
DefaultDirName={autopf}\{#AppName}
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
OutputDir=..\dist-installer
OutputBaseFilename=RawFrame-Setup-v{#AppVersion}
SetupIconFile=..\app\rawframe.ico
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
PrivilegesRequired=lowest

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Additional icons:"

[Files]
Source: "..\dist\RawFrame.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\app\rawframe.ico"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\app\assets\*"; DestDir: "{app}\assets"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\RawFrame.exe"; IconFilename: "{app}\rawframe.ico"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\RawFrame.exe"; IconFilename: "{app}\rawframe.ico"; Tasks: desktopicon

[Run]
Filename: "{app}\RawFrame.exe"; Description: "Launch {#AppName}"; Flags: nowait postinstall skipifsilent
