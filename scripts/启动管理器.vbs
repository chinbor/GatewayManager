Set ws = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")
dir = fso.GetParentFolderName(fso.GetParentFolderName(WScript.ScriptFullName))
py = dir & "\.venv\Scripts\pythonw.exe"
If Not fso.FileExists(py) Then
    py = "pythonw.exe"
End If
ws.CurrentDirectory = dir
ws.Run """" & py & """ """ & dir & "\app.py""", 0, False
