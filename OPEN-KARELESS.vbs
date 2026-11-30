' Double-click to run Kareless in a standalone window with NO command prompt.
' Run SETUP-WINDOWS.bat once first. Quit via the button in the app.
Option Explicit
Dim shell, fs, folder, runner, entry, cmd
Set shell = CreateObject("WScript.Shell")
Set fs = CreateObject("Scripting.FileSystemObject")
folder = fs.GetParentFolderName(WScript.ScriptFullName)
runner = folder & "\.venv\Scripts\pythonw.exe"
entry = folder & "\launcher.pyw"
If Not fs.FileExists(runner) Then
  MsgBox "Run SETUP-WINDOWS.bat once before opening Kareless.", vbExclamation, "Kareless"
  WScript.Quit(1)
End If
cmd = Chr(34) & runner & Chr(34) & " " & Chr(34) & entry & Chr(34)
shell.CurrentDirectory = folder
shell.Run cmd, 0, False
