Unicode true
Name "Kareless"
OutFile "Kareless-${RELEASE_VERSION}-Windows-x64-Setup.exe"
RequestExecutionLevel user
SetCompressor /SOLID lzma
ShowInstDetails show
Page instfiles

Section "Kareless"
    InitPluginsDir
    SetOutPath "$PLUGINSDIR\Kareless"
    ClearErrors
    File /r "Kareless\*"
    IfErrors failed
    ExecWait '"$PLUGINSDIR\Kareless\Kareless.exe" --install-bundle' $0
    IfErrors failed
    IntCmp $0 0 installed failed failed

    installed:
        SetOutPath "$LOCALAPPDATA\Programs\Kareless"
        CreateShortCut "$SMPROGRAMS\Kareless.lnk" "$LOCALAPPDATA\Programs\Kareless\Kareless.exe"
        Goto done
    failed:
        SetErrorLevel 1
        Abort "Kareless installation failed. Quit the old app with Quit & restore GPS, then retry."
    done:
SectionEnd
