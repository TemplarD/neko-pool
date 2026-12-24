; NekoPool — установщик для Windows (NSIS 3, Unicode, Windows 7+ / 10 / 11).
;
; Собирается на Linux/Windows:
;   makensis -DVERSION=0.3.0 -DSRC_DIR=... -DOUT_FILE=... installer.nsi
; или ./windows/build_windows.sh
;
; Что ставит:
;   • NekoPool (Python 3.8 embeddable + fastapi/uvicorn + app + web + трей pystray)
;   • ядро sing-box (официальная сборка legacy-windows-7) → core\sing-box.exe
;   • по желанию: Hiddify (найти установленный или скачать и установить тихо)
;   • по желанию: автозапуск трея при входе в Windows

Unicode true
!include "MUI2.nsh"
!include "LogicLib.nsh"
!include "FileFunc.nsh"

!ifndef VERSION
  !define VERSION "0.3.0"
!endif
!ifndef SRC_DIR
  !define SRC_DIR "."
!endif
!ifndef OUT_FILE
  !define OUT_FILE "NekoPool-Setup.exe"
!endif

!define APPNAME "NekoPool"
!define PUBLISHER "TemplarD"
!define HIDDIFY_URL "https://github.com/hiddify/hiddify-app/releases/download/v5.9.15/Hiddify-Windows-Setup-x64.exe"

Name "${APPNAME} ${VERSION}"
OutFile "${OUT_FILE}"
InstallDir "$LOCALAPPDATA\Programs\NekoPool"
InstallDirRegKey HKCU "Software\NekoPool" "InstallDir"
RequestExecutionLevel user
SetCompressor /SOLID lzma

!define MUI_ABORTWARNING
!define MUI_FINISHPAGE_RUN
!define MUI_FINISHPAGE_RUN_FUNCTION LaunchTray
!define MUI_FINISHPAGE_RUN_TEXT "Запустить NekoPool (трей)"

!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_COMPONENTS
!insertmacro MUI_PAGE_DIRECTORY
!insertmacro MUI_PAGE_INSTFILES
!insertmacro MUI_PAGE_FINISH

!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES

!insertmacro MUI_LANGUAGE "Russian"
!insertmacro MUI_LANGUAGE "English"

Var HiddifyExe
Var CoreExe

; ============================ секции ============================

Section "NekoPool: приложение, веб-панель, трей, MCP" SEC_MAIN
  SectionIn RO
  SetOutPath "$INSTDIR"
  File /r "${SRC_DIR}\python\*.*"
  File /r "${SRC_DIR}\app\*.*"
  File /r "${SRC_DIR}\web\*.*"
  File /r "${SRC_DIR}\assets\*.*"

  CreateDirectory "$SMPROGRAMS\NekoPool"
  CreateShortCut "$SMPROGRAMS\NekoPool\NekoPool (трей).lnk" "$INSTDIR\python\pythonw.exe" '"$INSTDIR\app\neko-pool.py" tray'
  CreateShortCut "$SMPROGRAMS\NekoPool\NekoPool (веб-панель).lnk" "$INSTDIR\python\python.exe" '"$INSTDIR\app\neko-pool.py" app'
  CreateShortCut "$SMPROGRAMS\NekoPool\Удалить NekoPool.lnk" "$INSTDIR\uninstall.exe"

  WriteUninstaller "$INSTDIR\uninstall.exe"
  WriteRegStr HKCU "Software\NekoPool" "InstallDir" "$INSTDIR"

  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\NekoPool" "DisplayName" "NekoPool ${VERSION}"
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\NekoPool" "DisplayVersion" "${VERSION}"
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\NekoPool" "Publisher" "${PUBLISHER}"
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\NekoPool" "DisplayIcon" "$INSTDIR\python\pythonw.exe"
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\NekoPool" "InstallLocation" "$INSTDIR"
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\NekoPool" "UninstallString" '"$INSTDIR\uninstall.exe"'
  WriteRegDWORD HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\NekoPool" "NoModify" 1
  WriteRegDWORD HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\NekoPool" "NoRepair" 1
SectionEnd

Section "Ядро sing-box (Windows 7+, рекомендуется)" SEC_CORE
  SetOutPath "$INSTDIR\core"
  File "${SRC_DIR}\core\sing-box.exe"
  StrCpy $CoreExe "$INSTDIR\core\sing-box.exe"
SectionEnd

Section "Hiddify: найти установленный или скачать (~51 МБ)" SEC_HIDDIFY
  Call DetectHiddify
  ${If} $HiddifyExe == ""
    MessageBox MB_YESNO|MB_ICONQUESTION "Hiddify не найден.$\nСкачать и установить Hiddify (Windows Setup x64, ~51 МБ) автоматически?" IDNO hiddify_skip
    DetailPrint "Скачивание Hiddify..."
    NSISdl::download "${HIDDIFY_URL}" "$TEMP\Hiddify-Setup.exe"
    Pop $0
    ${If} $0 == "success"
      DetailPrint "Тихая установка Hiddify..."
      ExecWait '"$TEMP\Hiddify-Setup.exe" /VERYSILENT /SUPPRESSMSGBOXES /NORESTART /SP-' $1
      Delete "$TEMP\Hiddify-Setup.exe"
      Call DetectHiddify
    ${Else}
      MessageBox MB_OK|MB_ICONEXCLAMATION "Не удалось скачать Hiddify ($0).$\nУстановите его вручную и укажите путь в настройках NekoPool."
    ${EndIf}
    hiddify_skip:
  ${EndIf}
  ${If} $HiddifyExe != ""
    DetailPrint "Hiddify: $HiddifyExe"
  ${EndIf}
SectionEnd

Section "Автозапуск трея при входе в Windows" SEC_AUTOSTART
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Run" "NekoPool" \
    '"$INSTDIR\python\pythonw.exe" "$INSTDIR\app\neko-pool.py" tray'
SectionEnd

Section "Uninstall"
  Delete "$SMPROGRAMS\NekoPool\NekoPool (трей).lnk"
  Delete "$SMPROGRAMS\NekoPool\NekoPool (веб-панель).lnk"
  Delete "$SMPROGRAMS\NekoPool\Удалить NekoPool.lnk"
  RMDir "$SMPROGRAMS\NekoPool"
  DeleteRegValue HKCU "Software\Microsoft\Windows\CurrentVersion\Run" "NekoPool"
  DeleteRegKey HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\NekoPool"
  DeleteRegKey HKCU "Software\NekoPool"
  RMDir /r "$INSTDIR"
  ; %LOCALAPPDATA%\neko-pool (настройки, история) оставляем — данные пользователя
SectionEnd

; ============================ функции ============================

Function DetectHiddify
  StrCpy $HiddifyExe ""
  ${If} $HiddifyExe == ""
  ${AndIf} ${FileExists} "$PROGRAMFILES\Hiddify\hiddify.exe"
    StrCpy $HiddifyExe "$PROGRAMFILES\Hiddify\hiddify.exe"
  ${EndIf}
  ${If} $HiddifyExe == ""
  ${AndIf} ${FileExists} "$PROGRAMFILES\Hiddify\HiddifyCli.exe"
    StrCpy $HiddifyExe "$PROGRAMFILES\Hiddify\HiddifyCli.exe"
  ${EndIf}
  ${If} $HiddifyExe == ""
  ${AndIf} ${FileExists} "$PROGRAMFILES32\Hiddify\hiddify.exe"
    StrCpy $HiddifyExe "$PROGRAMFILES32\Hiddify\hiddify.exe"
  ${EndIf}
  ${If} $HiddifyExe == ""
  ${AndIf} ${FileExists} "$LOCALAPPDATA\Programs\Hiddify\hiddify.exe"
    StrCpy $HiddifyExe "$LOCALAPPDATA\Programs\Hiddify\hiddify.exe"
  ${EndIf}
  ${If} $HiddifyExe == ""
  ${AndIf} ${FileExists} "$LOCALAPPDATA\Programs\Hiddify\HiddifyCli.exe"
    StrCpy $HiddifyExe "$LOCALAPPDATA\Programs\Hiddify\HiddifyCli.exe"
  ${EndIf}
  ${If} $HiddifyExe == ""
    ReadRegStr $0 HKCU "Software\Microsoft\Windows\CurrentVersion\App Paths\hiddify.exe" ""
    ${If} $0 != ""
      StrCpy $HiddifyExe $0
    ${EndIf}
  ${EndIf}
  ${If} $HiddifyExe == ""
    ReadRegStr $0 HKLM "Software\Microsoft\Windows\CurrentVersion\App Paths\hiddify.exe" ""
    ${If} $0 != ""
      StrCpy $HiddifyExe $0
    ${EndIf}
  ${EndIf}
  ; если рядом с hiddify.exe есть HiddifyCli.exe — берём его как ядро
  ${If} $HiddifyExe != ""
    ${GetParent} "$HiddifyExe" $0
    ${If} ${FileExists} "$0\HiddifyCli.exe"
      StrCpy $HiddifyExe "$0\HiddifyCli.exe"
    ${EndIf}
  ${EndIf}
FunctionEnd

Function WriteSettings
  ${If} $CoreExe == ""
  ${AndIf} ${FileExists} "$INSTDIR\core\sing-box.exe"
    StrCpy $CoreExe "$INSTDIR\core\sing-box.exe"
  ${EndIf}
  nsExec::ExecToLog '"$INSTDIR\python\python.exe" "$INSTDIR\app\write_settings.py" "$CoreExe" "$HiddifyExe"'
  Pop $0
FunctionEnd

Function .onInstSuccess
  Call WriteSettings
FunctionEnd

Function LaunchTray
  Exec '"$INSTDIR\python\pythonw.exe" "$INSTDIR\app\neko-pool.py" tray'
FunctionEnd

; ============================ описания ============================

LangString DESC_SEC_MAIN ${LANG_RUSSIAN} "NekoPool: веб-панель :8790, трей, встроенный супервизор пула и MCP-сервер (обязательно)."
LangString DESC_SEC_MAIN ${LANG_ENGLISH} "NekoPool: web panel :8790, tray, built-in pool supervisor and MCP server (required)."
LangString DESC_SEC_CORE ${LANG_RUSSIAN} "Ядро sing-box (legacy Windows 7+) — через него работают подписки и ноды."
LangString DESC_SEC_CORE ${LANG_ENGLISH} "sing-box core (legacy Windows 7+) — runs subscriptions and nodes."
LangString DESC_SEC_HIDDIFY ${LANG_RUSSIAN} "Найти установленный Hiddify или скачать/установить его тихо; путь сохранится в настройках."
LangString DESC_SEC_HIDDIFY ${LANG_ENGLISH} "Find installed Hiddify or download/install it silently; the path is saved to settings."
LangString DESC_SEC_AUTOSTART ${LANG_RUSSIAN} "Добавить трей NekoPool в автозагрузку текущего пользователя."
LangString DESC_SEC_AUTOSTART ${LANG_ENGLISH} "Run the NekoPool tray at sign-in for the current user."

!insertmacro MUI_FUNCTION_DESCRIPTION_BEGIN
  !insertmacro MUI_DESCRIPTION_TEXT ${SEC_MAIN} $(DESC_SEC_MAIN)
  !insertmacro MUI_DESCRIPTION_TEXT ${SEC_CORE} $(DESC_SEC_CORE)
  !insertmacro MUI_DESCRIPTION_TEXT ${SEC_HIDDIFY} $(DESC_SEC_HIDDIFY)
  !insertmacro MUI_DESCRIPTION_TEXT ${SEC_AUTOSTART} $(DESC_SEC_AUTOSTART)
!insertmacro MUI_FUNCTION_DESCRIPTION_END
