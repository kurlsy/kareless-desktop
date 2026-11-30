' Create a proper icon shortcut on the current user's Windows desktop.
Option Explicit
Dim shell, fs, folder, target, shortcut
Set shell = CreateObject("WScript.Shell")
Set fs = CreateObject("Scripting.FileSystemObject")
folder = fs.GetParentFolderName(WScript.ScriptFullName)
target = shell.SpecialFolders("Desktop") & "\Kareless.lnk"
Set shortcut = shell.CreateShortcut(target)
shortcut.TargetPath = shell.ExpandEnvironmentStrings("%SystemRoot%") & "\System32\wscript.exe"
shortcut.Arguments = Chr(34) & folder & "\OPEN-KARELESS.vbs" & Chr(34)
shortcut.WorkingDirectory = folder
shortcut.IconLocation = folder & "\assets\kareless.ico,0"
shortcut.Description = "Kareless 1.0.0 - location control without a console"
shortcut.Save
