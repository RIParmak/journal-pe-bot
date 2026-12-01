Option Explicit

' Starts the Telegram bot without a console window and waits for it to exit.
' Task Scheduler restarts the task if the bot crashes (non-zero exit code).

Dim fso, shell, dir, python, command, code

Set fso = CreateObject("Scripting.FileSystemObject")
Set shell = CreateObject("WScript.Shell")

dir = fso.GetParentFolderName(WScript.ScriptFullName)
python = dir & "\.venv\Scripts\python.exe"

If Not fso.FileExists(python) Then
    WScript.Quit 1
End If

command = """" & python & """ run.py"
shell.CurrentDirectory = dir
code = shell.Run(command, 0, True)
WScript.Quit code
