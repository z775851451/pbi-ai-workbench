Set fso = CreateObject("Scripting.FileSystemObject")
Set sh = CreateObject("WScript.Shell")
baseDir = fso.GetParentFolderName(WScript.ScriptFullName)
pyw = baseDir & "\.venv\Scripts\pythonw.exe"
script = baseDir & "\pbi_capsule_qt.py"
If Not fso.FileExists(pyw) Then
    MsgBox "找不到虚拟环境解释器：" & vbCrLf & pyw, vbCritical, "PBI Workbench"
    WScript.Quit 1
End If
sh.CurrentDirectory = baseDir
sh.Run """" & pyw & """ -X utf8 """ & script & """ --collapsed", 0, False
