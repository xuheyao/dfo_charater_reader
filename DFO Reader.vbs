Option Explicit
Dim fs, sh, folder, pythonExe, entry
Set fs = CreateObject("Scripting.FileSystemObject")
Set sh = CreateObject("WScript.Shell")
folder = fs.GetParentFolderName(WScript.ScriptFullName)
pythonExe = fs.BuildPath(folder, "runtime\pythonw.exe")
entry = fs.BuildPath(folder, "main.pyw")
If Not fs.FileExists(pythonExe) Then
  MsgBox "Portable Python is missing. Extract the complete DFO Reader package first.", 16, "DFO Reader"
  WScript.Quit 1
End If
sh.CurrentDirectory = folder
sh.Run Chr(34) & pythonExe & Chr(34) & " " & Chr(34) & entry & Chr(34), 1, False
