#define AppName "NetMender"

#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif

#ifndef SourceExe
  #error SourceExe define is required
#endif

#ifndef OutputDir
  #define OutputDir "."
#endif

#ifndef DefaultInstallDir
  #define DefaultInstallDir "C:\Apps\NetMender"
#endif

[Setup]
AppId={{9AF993AC-0D42-4F9E-A748-825EC4499C36}
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher=Zero-Tools
AppPublisherURL=https://github.com/Zero-Tools/NetMender
AppSupportURL=https://github.com/Zero-Tools/NetMender/issues
DefaultDirName={#DefaultInstallDir}
DefaultGroupName={#AppName}
OutputDir={#OutputDir}
OutputBaseFilename=NetMender-Setup-{#AppVersion}
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
PrivilegesRequired=admin
ArchitecturesInstallIn64BitMode=x64compatible
UninstallDisplayIcon={app}\NetMender.exe
DisableProgramGroupPage=no
ChangesAssociations=no
CloseApplications=yes
RestartApplications=no

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Additional icons:"

[Dirs]
Name: "{app}\Logs"

[Files]
Source: "{#SourceExe}"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{group}\{#AppName}"; Filename: "{app}\NetMender.exe"
Name: "{commondesktop}\{#AppName}"; Filename: "{app}\NetMender.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\NetMender.exe"; Description: "Launch {#AppName}"; Flags: nowait postinstall skipifsilent
