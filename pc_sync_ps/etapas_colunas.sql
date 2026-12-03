-- PCP Naves: diagnóstico da etapas.sql. Lista as colunas das tabelas de bips das etapas e de equipes (só leitura).
SET NOCOUNT ON;
SELECT c.TABLE_NAME AS [Tabela], c.COLUMN_NAME AS [Coluna], c.DATA_TYPE AS [Tipo]
FROM INFORMATION_SCHEMA.COLUMNS c
WHERE c.TABLE_NAME IN ('FBCORTEDOBRA', 'FBARMACAO', 'FBFORMA', 'FBFORMAARMACAO', 'FBCONCRETAGEM', 'LGACABAMENTO', 'FBEQUIPES')
ORDER BY c.TABLE_NAME, c.ORDINAL_POSITION;
