; Installer for Windows, built by build_windows.bat with Inno Setup 6.
[Setup]
AppName=LiveTrans
AppVersion=1.0.0
DefaultDirName={autopf}\LiveTrans
DefaultGroupName=LiveTrans
PrivilegesRequired=lowest
ArchitecturesInstallIn64BitMode=x64compatible
ArchitecturesAllowed=x64compatible
OutputDir=..\dist
OutputBaseFilename=LiveTrans-Setup
SetupIconFile=icon.ico
UninstallDisplayIcon={app}\LiveTrans.exe
Compression=lzma2
SolidCompression=yes

[Files]
Source: "..\dist\LiveTrans\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion

[Icons]
Name: "{group}\LiveTrans"; Filename: "{app}\LiveTrans.exe"
Name: "{userdesktop}\LiveTrans"; Filename: "{app}\LiveTrans.exe"; Tasks: desktopicon

[Tasks]
Name: desktopicon; Description: "创建桌面快捷方式"; Flags: unchecked

[Run]
Filename: "{app}\LiveTrans.exe"; Description: "启动 LiveTrans"; Flags: nowait postinstall skipifsilent
