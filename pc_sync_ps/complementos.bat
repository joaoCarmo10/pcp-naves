@echo off
cd /d "%~dp0"
echo Confere os complementos lidos do banco do Plannix com o relatorio de complementos exportado do Plannix.
echo Exporte o relatorio de complementos (o mesmo que voce me mandou) para Downloads antes de rodar.
echo Dica: se ele nao achar o arquivo, arraste o relatorio em cima deste complementos.bat.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0pcp_sync.ps1" complementos "%~1"
echo.
echo Mande o arquivo complementos_comparacao.txt desta pasta.
pause
