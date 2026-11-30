' Roda a sincronizacao + e-mail do planejamento no sabado as 12:00. Chamado pelo Agendador de Tarefas.
Set fso = CreateObject("Scripting.FileSystemObject")
pasta = fso.GetParentFolderName(WScript.ScriptFullName)
Set sh = CreateObject("WScript.Shell")
sh.CurrentDirectory = pasta
sh.Run "powershell.exe -NoProfile -ExecutionPolicy Bypass -File """ & pasta & "\pcp_sync.ps1"" agora", 0, False
