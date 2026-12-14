-- PCP Naves: diagnóstico da subformas.sql. Lista as colunas das tabelas usadas (só leitura).
SET NOCOUNT ON;
SELECT c.TABLE_NAME AS [Tabela], c.COLUMN_NAME AS [Coluna], c.DATA_TYPE AS [Tipo]
FROM INFORMATION_SCHEMA.COLUMNS c
WHERE c.TABLE_NAME IN ('PSUBFORMAS', 'PFORMAS', 'PSECAO', 'FBPROGRAMACAO')
ORDER BY c.TABLE_NAME, c.ORDINAL_POSITION;
