; Inno Setup 6 script to build a Windows Setup Installer (.exe)
; First run build_exe.bat so that dist\OpenVPN-RGB-Tester.exe exists.

[Setup]
AppName=OpenVPN RGB Tester
AppVersion=1.0.0
DefaultDirName={autopf}\OpenVPN RGB Tester
DefaultGroupName=OpenVPN RGB Tester
OutputDir=installer_output
OutputBaseFilename=OpenVPN-RGB-Tester-Setup
Compression=lzma2
SolidCompression=yes
PrivilegesRequired=admin
ArchitecturesInstallIn64BitMode=x64compatible
WizardStyle=modern

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Additional icons:"

[Files]
Source: "dist\OpenVPN-RGB-Tester.exe"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{group}\OpenVPN RGB Tester"; Filename: "{app}\OpenVPN-RGB-Tester.exe"
Name: "{autodesktop}\OpenVPN RGB Tester"; Filename: "{app}\OpenVPN-RGB-Tester.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\OpenVPN-RGB-Tester.exe"; Description: "Launch OpenVPN RGB Tester"; Flags: nowait postinstall skipifsilent
