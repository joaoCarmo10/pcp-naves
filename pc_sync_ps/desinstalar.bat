@echo off
schtasks /Delete /TN "PCP Naves - Sincronizar" /F
schtasks /Delete /TN "PCP Naves - Email sabado" /F 2>nul
echo Agendamento removido. Pode apagar esta pasta (o pcp_sync.ini tem a senha do Autodoc).
pause
