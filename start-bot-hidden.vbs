' Start the bot without a console window and open the web page.
' If the bot is already running, only open the page.
Set fso = CreateObject("Scripting.FileSystemObject")
dir = fso.GetParentFolderName(WScript.ScriptFullName)
Set sh = CreateObject("WScript.Shell")
url = "http://localhost:8000"

Function IsUp()
  Dim h, ok
  ok = False
  On Error Resume Next
  Set h = CreateObject("MSXML2.ServerXMLHTTP.6.0")
  h.setTimeouts 1000, 1000, 1000, 2000
  h.open "GET", url & "/", False
  h.send
  If Err.Number = 0 Then ok = True
  On Error GoTo 0
  IsUp = ok
End Function

If Not IsUp() Then
  sh.Run """" & dir & "\bot-background.bat""", 0, False
  For i = 1 To 45
    WScript.Sleep 1000
    If IsUp() Then Exit For
  Next
End If
sh.Run url
