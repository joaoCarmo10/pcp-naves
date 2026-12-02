-- PCP Naves: expedição e montagem de cada peça física (código de controle), direto do banco do Plannix.
--   carga programada  LGCARGA + LGPROGRAMACAOCARGAS (data e número da carga; a peça devolvida não conta)
--   expedida          LGCONTROLECARGA da carga com CARREGADO ou ESTRADA marcado (data de carregado)
--   na obra           MTMONTAGEMCARGA.DESCARREGADA (data de descarga)
--   montada           MTMONTAGEMCARGA.MONTADA (data de montagem)
--   plano de montagem MTPLANEJAMENTOMONTAGEMPECA (data e ordem da última revisão)
-- Uma linha por peça que tem alguma dessas informações. Só leitura.
-- {SIGLAS} é trocado pelo script pela lista das obras ativas no app.
-- Versão 1 (02/12).
SET NOCOUNT ON;
SET TRANSACTION ISOLATION LEVEL READ UNCOMMITTED;

WITH obras AS (
    SELECT o.CODOBRA
    FROM POBRAS o
    WHERE LTRIM(RTRIM(o.SIGLA)) IN ({SIGLAS}) OR LTRIM(RTRIM(o.CODOBRAEXTERNO)) IN ({SIGLAS})
),
rp AS (
    SELECT r.CODIGOCONTROLE, r.CODPECA
    FROM PJREGPROJETO r
    JOIN obras ob ON ob.CODOBRA = r.CODOBRA
    WHERE ISNULL(r.STATUS, '') <> 'D'
),
carga AS (
    SELECT c.CODIGOCONTROLE,
           MAX(pc.DATA) AS DATACARGA,
           MAX(pc.NUMCARGA) AS NUMCARGA,
           MAX(CASE WHEN ISNULL(cc.CARREGADO, 0) <> 0 OR ISNULL(cc.ESTRADA, 0) <> 0
                    THEN ISNULL(cc.DATACARREGADO, ISNULL(cc.DATA, pc.DATA)) END) AS DATAEXPEDIDA
    FROM LGCARGA c
    JOIN rp ON rp.CODIGOCONTROLE = c.CODIGOCONTROLE
    JOIN LGPROGRAMACAOCARGAS pc ON pc.CODPROGCARGAS = c.CODPROGCARGAS
    LEFT JOIN LGCONTROLECARGA cc ON cc.CODPROGCARGAS = c.CODPROGCARGAS
    WHERE ISNULL(c.DEVOLVIDA, 0) = 0
    GROUP BY c.CODIGOCONTROLE
),
mont AS (
    SELECT m.CODIGOCONTROLE,
           MAX(CASE WHEN ISNULL(m.DESCARREGADA, 0) <> 0 OR m.DATADESCARGA IS NOT NULL THEN ISNULL(m.DATADESCARGA, m.DATAMONTADA) END) AS DATADESCARGA,
           MAX(CASE WHEN ISNULL(m.MONTADA, 0) <> 0 OR m.DATAMONTADA IS NOT NULL THEN m.DATAMONTADA END) AS DATAMONTADA,
           MAX(CASE WHEN ISNULL(m.MONTADA, 0) <> 0 THEN 1 ELSE 0 END) AS MONTADA
    FROM MTMONTAGEMCARGA m
    JOIN rp ON rp.CODIGOCONTROLE = m.CODIGOCONTROLE
    WHERE ISNULL(m.DEVOLVIDA, 0) = 0
    GROUP BY m.CODIGOCONTROLE
),
planm AS (
    SELECT p.CODIGOCONTROLE, p.DATAMONTAGEM, p.ORDEMMONTAGEM,
           ROW_NUMBER() OVER (PARTITION BY p.CODIGOCONTROLE ORDER BY ISNULL(p.REVISAO, 0) DESC, p.CODPLANMONTAGEM DESC) AS n
    FROM MTPLANEJAMENTOMONTAGEMPECA p
    JOIN rp ON rp.CODIGOCONTROLE = p.CODIGOCONTROLE
)
SELECT
    rp.CODIGOCONTROLE                                   AS [Código],
    CONVERT(varchar(10), carga.DATACARGA, 23)           AS [Data carga],
    carga.NUMCARGA                                      AS [Carga],
    CONVERT(varchar(10), carga.DATAEXPEDIDA, 23)        AS [Data expedida],
    CONVERT(varchar(10), mont.DATADESCARGA, 23)         AS [Data descarga],
    CONVERT(varchar(10), mont.DATAMONTADA, 23)          AS [Data montada],
    mont.MONTADA                                        AS [Montada],
    CONVERT(varchar(10), planm.DATAMONTAGEM, 23)        AS [Data plano montagem],
    planm.ORDEMMONTAGEM                                 AS [Ordem montagem]
FROM rp
LEFT JOIN carga ON carga.CODIGOCONTROLE = rp.CODIGOCONTROLE
LEFT JOIN mont  ON mont.CODIGOCONTROLE = rp.CODIGOCONTROLE
LEFT JOIN planm ON planm.CODIGOCONTROLE = rp.CODIGOCONTROLE AND planm.n = 1
WHERE carga.CODIGOCONTROLE IS NOT NULL OR mont.CODIGOCONTROLE IS NOT NULL OR planm.CODIGOCONTROLE IS NOT NULL
ORDER BY rp.CODIGOCONTROLE;
