-- PCP Naves: subformas do Plannix, para a planilha de upload da programação. Só leitura.
--   CAT   PSUBFORMAS: catálogo (subforma, fôrma, seção, comprimento, se está desativada)
--   PROG  FBPROGRAMACAO dos últimos 240 dias: em que subforma cada peça foi programada no Plannix
--         (o app aprende daí qual subforma corresponde a cada fôrma do quadro)
-- Versão 1 (14/12).
SET NOCOUNT ON;
SET TRANSACTION ISOLATION LEVEL READ UNCOMMITTED;

SELECT 'CAT'                                   AS [Fonte],
       LTRIM(RTRIM(sf.NOMESUBFORMA))           AS [Subforma],
       LTRIM(RTRIM(f.NOMEFORMA))               AS [Forma],
       LTRIM(RTRIM(s.SECAO))                   AS [Seção],
       sf.COMPRIMENTO                          AS [Comprimento],
       CASE WHEN ISNULL(sf.DESATIVADA, 0) = 1 OR ISNULL(sf.DESABILITADA, 0) = 1 THEN 1 ELSE 0 END AS [Desativada],
       CAST(NULL AS varchar(30))               AS [Código],
       CAST(NULL AS varchar(10))               AS [Data]
FROM PSUBFORMAS sf
LEFT JOIN PFORMAS f ON f.CODFORMA = sf.CODFORMA
LEFT JOIN PSECAO s  ON s.CODSECAO = sf.CODSECAO
UNION ALL
SELECT 'PROG', LTRIM(RTRIM(sf.NOMESUBFORMA)), LTRIM(RTRIM(f.NOMEFORMA)), NULL, NULL, NULL,
       LTRIM(RTRIM(p.CODIGOCONTROLE)), CONVERT(varchar(10), p.DATA, 120)
FROM FBPROGRAMACAO p
JOIN PSUBFORMAS sf ON sf.CODSUBFORMA = p.CODSUBFORMA
LEFT JOIN PFORMAS f ON f.CODFORMA = sf.CODFORMA
WHERE p.DATA >= DATEADD(day, -240, GETDATE()) AND p.CODIGOCONTROLE IS NOT NULL
ORDER BY 1, 2, 8;
