@echo off
cd /d "%~dp0"
echo === PCP Naves - e-mail do planejamento no sabado as 12:00 ===
echo Cria uma tarefa no Agendador: todo sabado 12:00 roda a sincronizacao e manda o e-mail pelo Outlook deste computador.
echo O Outlook precisa estar configurado neste usuario do Windows. Este computador precisa estar ligado e com o usuario logado.
echo.
schtasks /Create /TN "PCP Naves - Email sabado" /TR "wscript.exe \"%~dp0rodar_email.vbs\"" /SC WEEKLY /D SAT /ST 12:00 /F
echo.
echo Pronto. Para testar: no app, Planejar - Proxima semana - Enviar teste; depois rode o rodar_agora.bat.
pause
