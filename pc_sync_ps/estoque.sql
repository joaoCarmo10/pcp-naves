-- PCP Naves: estoque de materiais (aço) do Plannix. Só leitura, sem dado de peça: só totais por material.
-- Fontes, uma por bloco (coluna [Fonte]):
--   CERT     QDCERTIFICADOS        entrada cadastrada (certificado do lote, nota, data de entrada, quantidade)
--   MOV      FBMOVIMENTOESTOQUE    movimentos de estoque (entrada/saída, como o Plannix marca em TIPOMOVIMENTO)
--   SALDO    FBSALDOESTOQUE        saldos gravados pelo Plannix (data e estoque)
--   MINMAX   FBMATERIALESTOQUE     estoque mínimo/médio/máximo
--   CONSUMO  FBACOPECA             aço das peças cortadas (corte e dobra), por aço e mês, desde a 1a entrada
--   VINC     FBCERTIFICADOPECA     aço das peças ligadas a cada certificado (consumo do lote)
-- O material aparece por três caminhos (PJACO direto, QDTIPOMATERIAL -> PJACO, GACOCONVERTE): o app escolhe o que bate.
-- Versão 1 (09/12).
SET NOCOUNT ON;
SET TRANSACTION ISOLATION LEVEL READ UNCOMMITTED;

DECLARE @ini datetime = (SELECT MIN(d) FROM (SELECT MIN(DATAENTRADA) AS d FROM QDCERTIFICADOS UNION ALL SELECT MIN(DATA) FROM FBMOVIMENTOESTOQUE) x);
SET @ini = DATEADD(month, -1, ISNULL(@ini, CONVERT(datetime, '20240101', 112)));

WITH corte AS (     -- 1o corte e dobra de cada peça
    SELECT CODIGOCONTROLE, MIN(DATAHORA) AS D FROM FBCORTEDOBRA GROUP BY CODIGOCONTROLE
),
consumo AS (
    SELECT a.CODIGOACO AS CODACO, CONVERT(varchar(7), c.D, 120) AS MES,
           SUM(ISNULL(a.PESO, 0)) AS P1, SUM(ISNULL(a.PESO, 0) * ISNULL(a.QUANTIDADE, 0)) AS P2, SUM(ISNULL(a.PESODISTRIBUIDO, 0)) AS P3,
           COUNT(DISTINCT a.CODIGOCONTROLE) AS N
    FROM FBACOPECA a
    JOIN corte c ON c.CODIGOCONTROLE = a.CODIGOCONTROLE
    WHERE c.D >= @ini
    GROUP BY a.CODIGOACO, CONVERT(varchar(7), c.D, 120)
),
vinc AS (
    SELECT f.CODCERTIFICADO, f.CODACO, MIN(c.D) AS D1, MAX(c.D) AS D2,
           SUM(ISNULL(a.PESO, 0)) AS P1, SUM(ISNULL(a.PESO, 0) * ISNULL(a.QUANTIDADE, 0)) AS P2, SUM(ISNULL(a.PESODISTRIBUIDO, 0)) AS P3,
           COUNT(DISTINCT f.CODIGOCONTROLE) AS N
    FROM FBCERTIFICADOPECA f
    LEFT JOIN FBACOPECA a ON a.CODIGOCONTROLE = f.CODIGOCONTROLE AND a.CODIGOACO = f.CODACO
    LEFT JOIN corte c ON c.CODIGOCONTROLE = f.CODIGOCONTROLE
    WHERE f.CODACO IS NOT NULL
    GROUP BY f.CODCERTIFICADO, f.CODACO
),
linhas AS (
    SELECT 'CERT' AS FONTE, CAST(c.CODCERTIFICADO AS varchar(20)) AS CHAVE, c.DATAENTRADA AS DATA, CAST(c.STATUS AS varchar(10)) AS MOV,
           CAST(c.TIPO AS varchar(10)) AS TIPOMAT, c.CODTIPOMATERIAL AS CODMAT, c.QTDE AS QTDE, c.VALORTOTAL AS P1, CAST(NULL AS numeric(18, 4)) AS P2,
           CAST(NULL AS numeric(18, 4)) AS P3, CAST(NULL AS int) AS N, c.CODUNIDADE AS UNID, c.NUMNOTA AS NOTA, c.NUMCERTIFICADO AS CERT,
           CAST(c.CODIGO AS varchar(60)) AS OBS, CAST(NULL AS int) AS OBRA, c.CODTIPOMATERIAL AS CODQD, CAST(NULL AS int) AS CODACO
    FROM QDCERTIFICADOS c
    UNION ALL
    SELECT 'MOV', CAST(m.CODMOVIMENTO AS varchar(20)), m.DATA, CAST(m.TIPOMOVIMENTO AS varchar(10)), CAST(m.TIPOMATERIAL AS varchar(10)), m.CODMATERIAL,
           m.QTDE, m.VALOR, NULL, NULL, NULL, m.CODUNIDADE, c.NUMNOTA, c.NUMCERTIFICADO, LEFT(m.OBS, 60), m.CODOBRA,
           m.CODMATERIAL, m.CODMATERIAL
    FROM FBMOVIMENTOESTOQUE m
    LEFT JOIN QDCERTIFICADOS c ON c.CODCERTIFICADO = m.CODCERTIFICADO
    UNION ALL
    SELECT 'SALDO', CAST(s.CODSALDO AS varchar(20)), s.DATA, '', CAST(s.TIPOMATERIAL AS varchar(10)), s.CODMATERIAL, s.ESTOQUE, NULL, NULL, NULL, NULL,
           s.CODUNIDADE, NULL, NULL, NULL, NULL, s.CODMATERIAL, s.CODMATERIAL
    FROM FBSALDOESTOQUE s
    UNION ALL
    SELECT 'MINMAX', CAST(e.CODESTOQUE AS varchar(20)), NULL, '', CAST(e.TIPOMATERIAL AS varchar(10)), e.CODMATERIAL, e.ESTOQUEMEDIO, e.ESTOQUEMINIMO,
           e.ESTOQUEMAXIMO, NULL, NULL, e.CODUNIDADE, NULL, NULL, NULL, NULL, e.CODMATERIAL, e.CODMATERIAL
    FROM FBMATERIALESTOQUE e
    UNION ALL
    SELECT 'CONSUMO', k.MES, CONVERT(datetime, REPLACE(k.MES, '-', '') + '01', 112), '', 'A', k.CODACO, NULL, k.P1, k.P2, k.P3, k.N, NULL, NULL, NULL, NULL, NULL, NULL, k.CODACO
    FROM consumo k
    UNION ALL
    SELECT 'VINC', CAST(v.CODCERTIFICADO AS varchar(20)), v.D1, CONVERT(varchar(10), v.D2, 120), 'A', v.CODACO, NULL, v.P1, v.P2, v.P3, v.N, NULL, NULL,
           c.NUMCERTIFICADO, NULL, NULL, c.CODTIPOMATERIAL, v.CODACO
    FROM vinc v
    LEFT JOIN QDCERTIFICADOS c ON c.CODCERTIFICADO = v.CODCERTIFICADO
)
SELECT
    l.FONTE                                   AS [Fonte],
    l.CHAVE                                   AS [Chave],
    CONVERT(varchar(16), l.DATA, 120)         AS [Data],
    LTRIM(RTRIM(l.MOV))                       AS [Mov],
    LTRIM(RTRIM(l.TIPOMAT))                   AS [Tipo material],
    l.CODMAT                                  AS [Cod material],
    l.QTDE                                    AS [Qtde],
    l.P1                                      AS [V1],
    l.P2                                      AS [V2],
    l.P3                                      AS [V3],
    l.N                                       AS [N],
    LTRIM(RTRIM(u.NOMEFANTASIA))              AS [Unidade],
    LTRIM(RTRIM(l.NOTA))                      AS [Nota],
    LTRIM(RTRIM(l.CERT))                      AS [Certificado],
    LTRIM(RTRIM(l.OBS))                       AS [Obs],
    LTRIM(RTRIM(ob.SIGLA))                    AS [Obra],
    LTRIM(RTRIM(t.TIPO))                      AS [QD tipo],
    LTRIM(RTRIM(jt.TIPOACO))                  AS [QD tipo aço],
    LTRIM(RTRIM(jt.BITOLA))                   AS [QD bitola],
    LTRIM(RTRIM(jt.PRODUTO))                  AS [QD produto],
    LTRIM(RTRIM(ja.TIPOACO))                  AS [Aço tipo],
    LTRIM(RTRIM(ja.BITOLA))                   AS [Aço bitola],
    LTRIM(RTRIM(ja.PRODUTO))                  AS [Aço produto],
    ja.PROTENDIDA                             AS [Aço protendido],
    LTRIM(RTRIM(g.TIPOACO))                   AS [Conv tipo],
    LTRIM(RTRIM(g.BITOLA))                    AS [Conv bitola],
    LTRIM(RTRIM(g.PRODUTO))                   AS [Conv produto]
FROM linhas l
LEFT JOIN GUNIDADES u       ON u.CODUNIDADE = l.UNID
LEFT JOIN POBRAS ob         ON ob.CODOBRA = l.OBRA
LEFT JOIN QDTIPOMATERIAL t  ON t.CODTIPOMATERIAL = l.CODQD
LEFT JOIN PJACO jt          ON jt.CODACO = t.CODACO
LEFT JOIN PJACO ja          ON ja.CODACO = l.CODACO
LEFT JOIN GACOCONVERTE g    ON g.CODACO = l.CODACO
ORDER BY l.FONTE, l.DATA, l.CHAVE;
