!macro customUnInstall
  IfFileExists "$APPDATA\@esisama\desktop\esisama-local.sqlite" ask_esisama_backup 0
  IfFileExists "$APPDATA\Esisama POS\esisama-local.sqlite" ask_esisama_backup 0
  IfFileExists "$APPDATA\@woopos\desktop\woopos-local.sqlite" ask_esisama_backup 0
  IfFileExists "$APPDATA\Fadron WooPOS\woopos-local.sqlite" ask_esisama_backup skip_esisama_backup

  ask_esisama_backup:
    MessageBox MB_YESNO|MB_ICONQUESTION "Would you like to create a restorable encrypted backup of your Esisama POS database before uninstalling?" IDNO skip_esisama_backup
    ExecWait '"$INSTDIR\Esisama POS.exe" --uninstall-backup'

  skip_esisama_backup:
!macroend
