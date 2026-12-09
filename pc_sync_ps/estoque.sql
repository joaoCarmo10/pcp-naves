-- PCP Naves: estoque de materiais do Plannix. Só leitura; sem dado de peça, só totais por material/obra/seção/mês.
-- Fontes (coluna [Fonte]):
--   CERT    QDCERTIFICADOS       entradas cadastradas (certificado do lote, nota, data de entrada, quantidade)
--   MOV     FBMOVIMENTOESTOQUE   movimentos de estoque lançados no Plannix
--   SALDO   FBSALDOESTOQUE       saldos gravados pelo Plannix
--   MINMAX  FBMATERIALESTOQUE    estoque mínimo/médio/máximo
--   SAIDA   saídas teóricas pela produção:
--             aço (A)       FBACOPECA (aço de cada peça) no mês do 1o corte e dobra da peça
--             concreto (C)  FBCONSUMOMATERIAL (insumos do traço de cada peça) no mês do consumo
--           por material, obra, seção, grupo e unidade
--   CHK     conferência do peso do aço: soma das posições x peso de aço da peça (PPECAS), por mês
-- Versão 3 (09/12): saídas por dia nos últimos 12 meses (para partir do ajuste de estoque no dia certo), por mês antes.
SET NOCOUNT ON;
SET TRANSACTION ISOLATION LEVEL READ UNCOMMITTED;

DECLARE @ini datetime = (SELECT MIN(d) FROM (SELECT MIN(DATAENTRADA) AS d FROM QDCERTIFICADOS UNION ALL SELECT MIN(DATA) FROM FBMOVIMENTOESTOQUE) x);
SET @ini = DATEADD(month, -1, ISNULL(@ini, CONVERT(datetime, '20240101', 112)));
SET @ini = DATEADD(day, 1 - DAY(@ini), CAST(CAST(@ini AS date) AS datetime));
DECLARE @dia datetime = DATEADD(month, -12, CAST(CAST(GETDATE() AS date) AS datetime));

WITH corte AS (     -- 1o corte e dobra de cada peça (a peça já cortada antes do início não entra)
    SELECT CODIGOCONTROLE, MIN(DATAHORA) AS D, MAX(CODUNIDADE) AS UNID FROM FBCORTEDOBRA GROUP BY CODIGOCONTROLE
),
peca AS (           -- obra e peça de projeto de cada código de controle
    SELECT CODIGOCONTROLE, MAX(CODOBRA) AS CODOBRA, MAX(CODPECA) AS CODPECA FROM PJREGPROJETO GROUP BY CODIGOCONTROLE
),
aco AS (            -- aço teórico de cada peça cortada, por aço
    SELECT a.CODIGOCONTROLE, a.CODIGOACO, a.CODOBRA, a.CODPECA, c.D, c.UNID,
           SUM(ISNULL(a.PESO, 0)) AS P, SUM(ISNULL(a.PESO, 0) * ISNULL(a.QUANTIDADE, 0)) AS PQ, SUM(ISNULL(a.PESODISTRIBUIDO, 0)) AS PD
    FROM FBACOPECA a
    JOIN corte c ON c.CODIGOCONTROLE = a.CODIGOCONTROLE
    WHERE c.D >= @ini
    GROUP BY a.CODIGOCONTROLE, a.CODIGOACO, a.CODOBRA, a.CODPECA, c.D, c.UNID
),
said AS (
    SELECT 'A' AS TIPO, a.CODIGOACO AS CODMAT, CASE WHEN a.D >= @dia THEN CONVERT(varchar(10), a.D, 120) ELSE CONVERT(varchar(7), a.D, 120) END AS MES, a.CODOBRA, a.CODPECA, a.UNID, CAST(NULL AS int) AS TEMTRACO,
           a.P AS Q, a.PD AS Q1, a.PQ AS Q2, a.CODIGOCONTROLE
    FROM aco a
    UNION ALL
    SELECT 'C', m.CODMATERIAL, CASE WHEN m.DATACONSUMO >= @dia THEN CONVERT(varchar(10), m.DATACONSUMO, 120) ELSE CONVERT(varchar(7), m.DATACONSUMO, 120) END, p.CODOBRA, p.CODPECA, m.CODUNIDADE, CASE WHEN m.CODTRACO IS NULL THEN 0 ELSE 1 END,
           ISNULL(m.QUANTIDADE, 0), ISNULL(m.QTDRATEIO, 0), ISNULL(m.VOLUME, 0), m.CODIGOCONTROLE
    FROM FBCONSUMOMATERIAL m
    LEFT JOIN peca p ON p.CODIGOCONTROLE = m.CODIGOCONTROLE
    WHERE m.DATACONSUMO >= @ini
),
saidas AS (
    SELECT s.TIPO, s.CODMAT, s.MES, s.CODOBRA, pp.CODPRODUTO, s.UNID, MAX(s.TEMTRACO) AS TEMTRACO,
           SUM(s.Q) AS Q, SUM(s.Q1) AS Q1, SUM(s.Q2) AS Q2, COUNT(DISTINCT s.CODIGOCONTROLE) AS N
    FROM said s
    LEFT JOIN PPECAS pp ON pp.CODPECA = s.CODPECA
    GROUP BY s.TIPO, s.CODMAT, s.MES, s.CODOBRA, pp.CODPRODUTO, s.UNID
),
chk AS (            -- peso de aço por peça: posições x cadastro da peça
    SELECT CONVERT(varchar(7), x.D, 120) AS MES, SUM(x.P) AS P, SUM(x.PQ) AS PQ, SUM(ISNULL(pp.PESOTOTALACO, 0)) AS PT, COUNT(*) AS N
    FROM (SELECT CODIGOCONTROLE, MAX(CODPECA) AS CODPECA, MIN(D) AS D, SUM(P) AS P, SUM(PQ) AS PQ FROM aco GROUP BY CODIGOCONTROLE) x
    LEFT JOIN PPECAS pp ON pp.CODPECA = x.CODPECA
    GROUP BY CONVERT(varchar(7), x.D, 120)
),
linhas AS (
    SELECT 'CERT' AS FONTE, CAST(c.CODCERTIFICADO AS varchar(20)) AS CHAVE, c.DATAENTRADA AS DATA, CAST(c.STATUS AS varchar(10)) AS MOV,
           CAST(c.TIPO AS varchar(10)) AS TIPOMAT, c.CODTIPOMATERIAL AS CODMAT, c.QTDE AS QTDE, c.VALORTOTAL AS V1, CAST(NULL AS numeric(18, 4)) AS V2,
           CAST(NULL AS int) AS N, CAST(c.CODUNIDADE AS int) AS UNID, c.NUMNOTA AS NOTA, c.NUMCERTIFICADO AS CERT, CAST(c.CODIGO AS varchar(60)) AS OBS,
           CAST(NULL AS int) AS OBRA, CAST(NULL AS int) AS PRODUTO, c.CODTIPOMATERIAL AS CODQD, CAST(NULL AS int) AS CODACO, CAST(NULL AS int) AS CODCONC
    FROM QDCERTIFICADOS c
    UNION ALL
    SELECT 'MOV', CAST(m.CODMOVIMENTO AS varchar(20)), m.DATA, CAST(m.TIPOMOVIMENTO AS varchar(10)), CAST(m.TIPOMATERIAL AS varchar(10)), m.CODMATERIAL,
           m.QTDE, m.VALOR, NULL, NULL, m.CODUNIDADE, c.NUMNOTA, c.NUMCERTIFICADO, LEFT(m.OBS, 60), m.CODOBRA, NULL, m.CODMATERIAL, m.CODMATERIAL, m.CODMATERIAL
    FROM FBMOVIMENTOESTOQUE m
    LEFT JOIN QDCERTIFICADOS c ON c.CODCERTIFICADO = m.CODCERTIFICADO
    UNION ALL
    SELECT 'SALDO', CAST(s.CODSALDO AS varchar(20)), s.DATA, '', CAST(s.TIPOMATERIAL AS varchar(10)), s.CODMATERIAL, s.ESTOQUE, NULL, NULL, NULL,
           s.CODUNIDADE, NULL, NULL, NULL, NULL, NULL, s.CODMATERIAL, s.CODMATERIAL, s.CODMATERIAL
    FROM FBSALDOESTOQUE s
    UNION ALL
    SELECT 'MINMAX', CAST(e.CODESTOQUE AS varchar(20)), NULL, '', CAST(e.TIPOMATERIAL AS varchar(10)), e.CODMATERIAL, e.ESTOQUEMEDIO, e.ESTOQUEMINIMO,
           e.ESTOQUEMAXIMO, NULL, e.CODUNIDADE, NULL, NULL, NULL, NULL, NULL, e.CODMATERIAL, e.CODMATERIAL, e.CODMATERIAL
    FROM FBMATERIALESTOQUE e
    UNION ALL
    SELECT 'SAIDA', s.MES, CONVERT(datetime, REPLACE(LEFT(s.MES + '-01', 10), '-', ''), 112), CAST(s.TEMTRACO AS varchar(10)), s.TIPO, s.CODMAT, s.Q, s.Q1, s.Q2, s.N,
           s.UNID, NULL, NULL, NULL, s.CODOBRA, s.CODPRODUTO, NULL,
           CASE WHEN s.TIPO = 'A' OR s.TEMTRACO = 0 THEN s.CODMAT END, CASE WHEN s.TIPO = 'C' THEN s.CODMAT END
    FROM saidas s
    UNION ALL
    SELECT 'CHK', k.MES, CONVERT(datetime, REPLACE(k.MES, '-', '') + '01', 112), '', 'A', NULL, k.P, k.PQ, k.PT, k.N,
           NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL
    FROM chk k
)
SELECT
    l.FONTE                                   AS [Fonte],
    l.CHAVE                                   AS [Chave],
    CONVERT(varchar(16), l.DATA, 120)         AS [Data],
    LTRIM(RTRIM(l.MOV))                       AS [Mov],
    LTRIM(RTRIM(l.TIPOMAT))                   AS [Tipo material],
    l.CODMAT                                  AS [Cod material],
    l.QTDE                                    AS [Qtde],
    l.V1                                      AS [V1],
    l.V2                                      AS [V2],
    l.N                                       AS [N],
    LTRIM(RTRIM(u.NOMEFANTASIA))              AS [Unidade],
    LTRIM(RTRIM(l.NOTA))                      AS [Nota],
    LTRIM(RTRIM(l.CERT))                      AS [Certificado],
    LTRIM(RTRIM(l.OBS))                       AS [Obs],
    LTRIM(RTRIM(ob.SIGLA))                    AS [Obra],
    LTRIM(RTRIM(ob.NOMEOBRA))                 AS [Nome obra],
    LTRIM(RTRIM(sc.SECAO))                    AS [Seção],
    LTRIM(RTRIM(gp.GRUPOPRODUTO))             AS [Grupo],
    LTRIM(RTRIM(t.TIPO))                      AS [QD tipo],
    LTRIM(RTRIM(jt.TIPOACO))                  AS [QD tipo aço],
    LTRIM(RTRIM(jt.BITOLA))                   AS [QD bitola],
    LTRIM(RTRIM(jt.PRODUTO))                  AS [QD produto],
    LTRIM(RTRIM(ct.NOMECAMPO))                AS [QD concreto],
    LTRIM(RTRIM(ja.TIPOACO))                  AS [Aço tipo],
    LTRIM(RTRIM(ja.BITOLA))                   AS [Aço bitola],
    LTRIM(RTRIM(ja.PRODUTO))                  AS [Aço produto],
    ja.PROTENDIDA                             AS [Aço protendido],
    LTRIM(RTRIM(cm.NOMECAMPO))                AS [Insumo],
    LTRIM(RTRIM(cm.TIPO))                     AS [Insumo tipo]
FROM linhas l
LEFT JOIN GUNIDADES u            ON u.CODUNIDADE = l.UNID
LEFT JOIN POBRAS ob              ON ob.CODOBRA = l.OBRA
LEFT JOIN GPRODUTOS gpr          ON gpr.CODPRODUTO = l.PRODUTO
LEFT JOIN PSECAO sc              ON sc.CODSECAO = gpr.CODSECAO
LEFT JOIN PGRUPOPRODUTO gp       ON gp.CODGRUPOPRODUTO = gpr.CODGRUPO
LEFT JOIN QDTIPOMATERIAL t       ON t.CODTIPOMATERIAL = l.CODQD
LEFT JOIN PJACO jt               ON jt.CODACO = t.CODACO
LEFT JOIN GTABDINAMTRACO ct      ON ct.CODIGO = t.CODCONCRETO
LEFT JOIN PJACO ja               ON ja.CODACO = l.CODACO
LEFT JOIN GTABDINAMTRACO cm      ON cm.CODIGO = l.CODCONC
ORDER BY l.FONTE, l.DATA, l.CHAVE;
