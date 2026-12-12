[Setup]
AppId=PocketDock.Research
AppName=PocketDock
AppVersion=0.3.0-rc.5
AppPublisher=PocketDock
DefaultDirName={localappdata}\Programs\PocketDock
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=..\dist
OutputBaseFilename=PocketDock-Setup
Compression=lzma2
SolidCompression=yes
DisableProgramGroupPage=yes
UninstallDisplayName=PocketDock Research Beta

[Files]
Source: "..\*.py"; Excludes: "test_*.py"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\static\*"; DestDir: "{app}\static"; Flags: recursesubdirs ignoreversion
Source: "..\tools\af2_v1_anchors.tsv"; DestDir: "{app}\tools"
Source: "..\tools\Vina-LICENSE"; DestDir: "{app}\tools"
Source: "uv.exe"; DestDir: "{app}\tools"; Flags: ignoreversion
Source: "uv-LICENSE.txt"; DestDir: "{app}\tools"
Source: "requirements.lock"; DestDir: "{app}"; Flags: ignoreversion
Source: "PocketDock.cmd"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\README.md"; DestDir: "{app}"
Source: "..\README.ko.md"; DestDir: "{app}"
Source: "..\docs\Results.md"; DestDir: "{app}\docs"
Source: "..\docs\Reference-KO.md"; DestDir: "{app}\docs"
Source: "..\docs\cluster-audit.md"; DestDir: "{app}\docs"
Source: "..\docs\Release-Notes.md"; DestDir: "{app}\docs"
Source: "..\docs\QuickStart-*.pdf"; DestDir: "{app}\docs"
Source: "..\docs\Release-Notes.md"; DestDir: "{app}"
Source: "..\dist\QuickStart-*.pdf"; DestDir: "{app}"; Flags: skipifsourcedoesntexist
Source: "..\dist\Third-Party-Notices.txt"; DestDir: "{app}"; Flags: skipifsourcedoesntexist

[Icons]
Name: "{autodesktop}\PocketDock"; Filename: "{app}\PocketDock.cmd"; WorkingDir: "{app}"
Name: "{autoprograms}\PocketDock"; Filename: "{app}\PocketDock.cmd"; WorkingDir: "{app}"

[Run]
Filename: "{app}\PocketDock.cmd"; Description: "Start PocketDock"; WorkingDir: "{app}"; Flags: postinstall nowait skipifsilent shellexec

[UninstallDelete]
Type: filesandordirs; Name: "{app}\.venv"
Type: filesandordirs; Name: "{app}\__pycache__"
Type: files; Name: "{app}\tools\vina.exe"
