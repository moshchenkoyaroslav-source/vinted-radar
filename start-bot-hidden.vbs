' Запуск бота без окна терминала. Двойной клик; остановить — stop-bot.bat
Set fso = CreateObject("Scripting.FileSystemObject")
dir = fso.GetParentFolderName(WScript.ScriptFullName)
Set sh = CreateObject("WScript.Shell")
sh.Run """" & dir & "\bot-background.bat""", 0, False
