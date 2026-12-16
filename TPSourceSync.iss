; Script Inno Setup 6 (tùy chọn) để tạo file TPSourceSync-Setup.exe chuẩn Windows
[Setup]
AppName=TP Source Sync
AppVersion=2.0.0
AppPublisher=Hanoi Residences
DefaultDirName={localappdata}\Programs\TPSourceSync
DefaultGroupName=TP Source Sync
OutputDir=dist_installer
OutputBaseFilename=TPSourceSync-Setup-2.0.0
SetupIconFile=assets\icon.ico
Compression=lzma2
SolidCompression=yes
PrivilegesRequired=lowest

[Tasks]
Name: "desktopicon"; Description: "Tạo biểu tượng ngoài Desktop"; GroupDescription: "Tiện ích:"; Flags: checkedonce

[Files]
Source: "dist\TPSourceSync\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\TP Source Sync"; Filename: "{app}\TPSourceSync.exe"
Name: "{autodesktop}\TP Source Sync"; Filename: "{app}\TPSourceSync.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\TPSourceSync.exe"; Description: "Mở TP Source Sync ngay"; Flags: nowait postinstall skipifsilent
