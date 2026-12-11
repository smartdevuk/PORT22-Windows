Unicode True
RequestExecutionLevel user
ManifestDPIAware true
SetCompressor /SOLID lzma
CRCCheck force

!include "MUI2.nsh"
!include "x64.nsh"
!include "WinVer.nsh"
!define URL "https://github.com/smartdevuk/PORT22-Windows"
!define UNINSTALL_KEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\PORT22"

Name "PORT22"
OutFile "..\dist\PORT22-${VERSION}-windows-x64-setup.exe"
InstallDir "$LOCALAPPDATA\Programs\PORT22"
VIProductVersion "${VERSION}.0"
VIAddVersionKey "ProductName" "PORT22"
VIAddVersionKey "CompanyName" "smartdevuk"
VIAddVersionKey "FileDescription" "PORT22 for Windows Setup"
VIAddVersionKey "FileVersion" "${VERSION}"
VIAddVersionKey "ProductVersion" "${VERSION}"
VIAddVersionKey "LegalCopyright" "Copyright 2026 smartdevuk"

!define MUI_ICON "..\build\port22.ico"
!define MUI_UNICON "..\build\port22.ico"
!define MUI_ABORTWARNING
!define MUI_WELCOMEPAGE_TEXT "Install PORT22 for your Windows account. You can launch it from the Start menu.$\r$\n$\r$\nClose PORT22 before continuing. Your saved connections and transfer history will be preserved."
!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_INSTFILES
!define MUI_FINISHPAGE_RUN "$INSTDIR\PORT22.exe"
!define MUI_FINISHPAGE_SHOWREADME
!define MUI_FINISHPAGE_SHOWREADME_TEXT "Create a desktop shortcut"
!define MUI_FINISHPAGE_SHOWREADME_FUNCTION DesktopShortcut
!insertmacro MUI_PAGE_FINISH
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE "English"

Function .onInit
    ${IfNot} ${IsNativeAMD64}
    ${OrIfNot} ${AtLeastWin10}
        MessageBox MB_OK|MB_ICONSTOP "PORT22 requires Windows 10 or later on an x64 PC." /SD IDOK
        Abort
    ${EndIf}
FunctionEnd

Function DesktopShortcut
    SetOutPath "$INSTDIR"
    CreateShortcut "$DESKTOP\PORT22.lnk" "$INSTDIR\PORT22.exe"
FunctionEnd

; Refuse an in-use upgrade or uninstall before touching any installed files.
!macro CheckClosed
    IfFileExists "$INSTDIR\PORT22.exe" 0 available
    retry:
        ClearErrors
        FileOpen $0 "$INSTDIR\PORT22.exe" a
        IfErrors 0 closehandle
        MessageBox MB_RETRYCANCEL|MB_ICONEXCLAMATION "Please close PORT22 and select Retry." /SD IDCANCEL IDRETRY retry
        Abort
    closehandle:
        FileClose $0
    available:
!macroend

Section "PORT22"
    !insertmacro CheckClosed
    SetOutPath "$INSTDIR"
    File /r "..\dist\PORT22\*"
    WriteUninstaller "$INSTDIR\Uninstall.exe"
    CreateShortcut "$SMPROGRAMS\PORT22.lnk" "$INSTDIR\PORT22.exe"
    WriteRegStr HKCU "${UNINSTALL_KEY}" "DisplayName" "PORT22"
    WriteRegStr HKCU "${UNINSTALL_KEY}" "DisplayVersion" "${VERSION}"
    WriteRegStr HKCU "${UNINSTALL_KEY}" "Publisher" "smartdevuk"
    WriteRegStr HKCU "${UNINSTALL_KEY}" "URLInfoAbout" "${URL}"
    WriteRegStr HKCU "${UNINSTALL_KEY}" "DisplayIcon" "$INSTDIR\PORT22.exe"
    WriteRegStr HKCU "${UNINSTALL_KEY}" "InstallLocation" "$INSTDIR"
    WriteRegStr HKCU "${UNINSTALL_KEY}" "UninstallString" '"$INSTDIR\Uninstall.exe"'
    WriteRegStr HKCU "${UNINSTALL_KEY}" "QuietUninstallString" '"$INSTDIR\Uninstall.exe" /S'
    WriteRegDWORD HKCU "${UNINSTALL_KEY}" "NoModify" 1
    WriteRegDWORD HKCU "${UNINSTALL_KEY}" "NoRepair" 1
SectionEnd

Section "Uninstall"
    !insertmacro CheckClosed
    !include "..\build\remove.nsh"
    Delete "$SMPROGRAMS\PORT22.lnk"
    Delete "$DESKTOP\PORT22.lnk"
    Delete "$INSTDIR\Uninstall.exe"
    RMDir "$INSTDIR"
    DeleteRegKey HKCU "${UNINSTALL_KEY}"
SectionEnd
