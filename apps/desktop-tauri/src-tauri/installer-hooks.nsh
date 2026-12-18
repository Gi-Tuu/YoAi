; Ensure desktop and Start Menu shortcuts exist after install/update.
; Tauri's NSIS template skips shortcut creation when invoked by the updater
; with /P /UPDATE, and the finish-page checkbox is skipped in passive mode.
; Re-creating them in POSTINSTALL ensures every install and auto-update
; restores missing shortcuts without requiring user interaction.
!macro NSIS_HOOK_POSTINSTALL
  ${If} $NoShortcutMode = 1
    ; explicit /NS: user asked for no shortcuts
  ${Else}
    CreateShortcut "$DESKTOP\${PRODUCTNAME}.lnk" "$INSTDIR\${MAINBINARYNAME}.exe"
    CreateShortcut "$SMPROGRAMS\${PRODUCTNAME}.lnk" "$INSTDIR\${MAINBINARYNAME}.exe"
  ${EndIf}
!macroend