; Ensure desktop and Start Menu shortcuts exist after install/update.
; Tauri's NSIS template skips shortcut creation when invoked by the updater
; with /P /UPDATE, and the finish-page checkbox is skipped in passive mode.
; Re-creating them in POSTINSTALL ensures every install and auto-update
; restores missing shortcuts without requiring user interaction.
!macro NSIS_HOOK_PREINSTALL
  ; Remove stale versioned yai-agent-core dist-info folders before unpacking files.
  ; Overlay installs otherwise leave older *.dist-info folders behind and
  ; importlib.metadata may report an old core version (e.g. picking 0.62.7/0.62.8).
  Push $0
  Push $1
  Push ""
  FindFirst $0 $1 "$INSTDIR\resources\python\Lib\site-packages\yai_agent_core-*.dist-info"
  loop_core_dist:
    StrCmp $1 "" done_collect_core
    Push $1
    FindNext $0 $1
    Goto loop_core_dist
  done_collect_core:
  FindClose $0
  pop_core_dist:
    Pop $1
    StrCmp $1 "" done_clean_core
    RMDir /r "$INSTDIR\resources\python\Lib\site-packages\$1"
    Goto pop_core_dist
  done_clean_core:
  Pop $1
  Pop $0
  ; Remove retired standalone workbench bridge and iframe bundle from older installs.
  Delete "$INSTDIR\resources\runtime\workbench_bridge.py"
  RMDir /r "$INSTDIR\resources\runtime\workbench_bundle"
  RMDir /r "$INSTDIR\resources\runtime\__pycache__"
!macroend

!macro NSIS_HOOK_POSTINSTALL
  ${If} $NoShortcutMode = 1
    ; explicit /NS: user asked for no shortcuts
  ${Else}
    CreateShortcut "$DESKTOP\${PRODUCTNAME}.lnk" "$INSTDIR\${MAINBINARYNAME}.exe"
    CreateShortcut "$SMPROGRAMS\${PRODUCTNAME}.lnk" "$INSTDIR\${MAINBINARYNAME}.exe"
  ${EndIf}
!macroend