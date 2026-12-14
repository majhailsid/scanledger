; Inno Setup script for the scanledger Windows installer.
; Build after PyInstaller:  iscc /DAppVersion=0.1.0 packaging\installer.iss
;
; Installs per user (no administrator rights needed) into
; %LOCALAPPDATA%\Programs\scanledger. Your data (database, page previews,
; exports) lives separately in %LOCALAPPDATA%\scanledger and is kept when
; scanledger is uninstalled.

#ifndef AppVersion
  #define AppVersion "0.1.0"
#endif

[Setup]
AppId={{6B1B2F7E-3C1E-4C55-9E77-5C2B0A8D4E21}
AppName=scanledger
AppVersion={#AppVersion}
AppPublisher=scanledger
DefaultDirName={localappdata}\Programs\scanledger
DefaultGroupName=scanledger
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
OutputDir=..\dist
OutputBaseFilename=scanledger-setup-{#AppVersion}
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
MinVersion=10.0
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
; In-app updates run this installer silently while scanledger is closing.
CloseApplications=force
RestartApplications=no

[Files]
Source: "..\dist\scanledger\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion

[Icons]
Name: "{autoprograms}\scanledger"; Filename: "{app}\scanledger.exe"
Name: "{autodesktop}\scanledger"; Filename: "{app}\scanledger.exe"; Tasks: desktopicon

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; Flags: unchecked

[Run]
Filename: "{app}\scanledger.exe"; Description: "Start scanledger"; Flags: nowait postinstall skipifsilent
; After an in-app (silent) update, reopen scanledger.
Filename: "{app}\scanledger.exe"; Flags: nowait; Check: WizardSilent
