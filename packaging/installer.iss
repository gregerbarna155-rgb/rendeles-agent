; Inno Setup telepítő a Rendelésrögzítő agenthez.
; Frissítéskor a config.yaml, secrets\, data\ és logs\ NEM íródik felül, csak a program.
#define AppVersion Trim(FileRead(FileOpen("..\VERSION")))

[Setup]
AppId={{7B6C2E1A-4F2D-4C1B-9E3A-5D8A2B1C0F11}
AppName=Rendelésrögzítő agent
AppVersion={#AppVersion}
DefaultDirName={sd}\RendelesAgent
DisableProgramGroupPage=yes
OutputDir=..\dist\installer
OutputBaseFilename=RendelesAgent-Telepito-{#AppVersion}
Compression=lzma2
SolidCompression=yes
PrivilegesRequired=admin
CloseApplications=yes

[Languages]
Name: "hu"; MessagesFile: "compiler:Languages\Hungarian.isl"

[Files]
Source: "..\dist\RendelesAgent\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion
Source: "..\config.example.yaml"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\config.example.yaml"; DestDir: "{app}"; DestName: "config.yaml"; Flags: onlyifdoesntexist uninsneveruninstall
Source: "..\tests\*"; DestDir: "{app}\tests"; Flags: ignoreversion
Source: "..\TELEPITES.md"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\VERSION"; DestDir: "{app}"; Flags: ignoreversion

[Dirs]
Name: "{app}\secrets"; Flags: uninsneveruninstall; Permissions: users-modify
Name: "{app}\data"; Flags: uninsneveruninstall; Permissions: users-modify
Name: "{app}\logs"; Flags: uninsneveruninstall; Permissions: users-modify
Name: "{app}"; Permissions: users-modify

[Icons]
Name: "{autoprograms}\Rendelésrögzítő\Kezelőfelület"; Filename: "{app}\RendelesAgent.exe"; Parameters: "--ui"; WorkingDir: "{app}"
Name: "{autodesktop}\Rendelésrögzítő"; Filename: "{app}\RendelesAgent.exe"; Parameters: "--ui"; WorkingDir: "{app}"
Name: "{autoprograms}\Rendelésrögzítő\Beállítások szerkesztése"; Filename: "notepad.exe"; Parameters: """{app}\config.yaml"""
Name: "{autoprograms}\Rendelésrögzítő\Beállítások ellenőrzése"; Filename: "{app}\RendelesAgent.exe"; Parameters: "--check"; WorkingDir: "{app}"
Name: "{autoprograms}\Rendelésrögzítő\Kulcsok mappája"; Filename: "{app}\secrets"
Name: "{autoprograms}\Rendelésrögzítő\Naplók"; Filename: "{app}\logs"

[Run]
; Automatikus indítás bejelentkezéskor, a háttérben (Feladatütemező). Előtte leállítja a futó példányt.
Filename: "schtasks.exe"; Parameters: "/End /TN ""RendelesAgent"""; Flags: runhidden; StatusMsg: "Futó példány leállítása..."
Filename: "schtasks.exe"; Parameters: "/Create /F /TN ""RendelesAgent"" /SC ONLOGON /RL LIMITED /TR ""\""{app}\RendelesAgent.exe\"""""; Flags: runhidden; StatusMsg: "Automatikus indítás beállítása..."
Filename: "schtasks.exe"; Parameters: "/Run /TN ""RendelesAgent"""; Flags: runhidden; StatusMsg: "Agent indítása..."
Filename: "{app}\RendelesAgent.exe"; Parameters: "--ui"; WorkingDir: "{app}"; Description: "Kezelőfelület megnyitása"; Flags: postinstall nowait skipifsilent
Filename: "notepad.exe"; Parameters: """{app}\config.yaml"""; Description: "Beállítások megnyitása most"; Flags: postinstall nowait skipifsilent unchecked

[UninstallRun]
Filename: "schtasks.exe"; Parameters: "/End /TN ""RendelesAgent"""; Flags: runhidden; RunOnceId: "EndTask"
Filename: "schtasks.exe"; Parameters: "/Delete /F /TN ""RendelesAgent"""; Flags: runhidden; RunOnceId: "DelTask"
