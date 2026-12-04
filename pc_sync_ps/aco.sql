-- PCP Naves: aço de cada peça por bitola (cadastro de armação do Plannix), direto do banco.
-- Uma linha por peça física (código de controle), aço (tipo + bitola) e origem:
--   peca         PJACOPECA         lista de armação da peça de projeto (posições), peso por unidade
--   complemento  PJACOCOMPLEMENTO  aço dos complementos (consolo etc.) x quantidade do complemento na peça
-- PJACO dá o tipo (CA-50, CA-60, CP-190...), a bitola e se é protendido. Só leitura.
-- {SIGLAS} é trocado pelo script pela lista das obras ativas no app.
-- Versão 1 (01/12). Sai o peso como está no Plannix e o peso x quantidade da posição: o app escolhe o que bate com o
-- peso de aço da peça (PPECAS) e avisa se nenhum bater.
SET NOCOUNT ON;
SET TRANSACTION ISOLATION LEVEL READ UNCOMMITTED;

WITH obras AS (
    SELECT o.CODOBRA, o.SIGLA
    FROM POBRAS o
    WHERE LTRIM(RTRIM(o.SIGLA)) IN ({SIGLAS}) OR LTRIM(RTRIM(o.CODOBRAEXTERNO)) IN ({SIGLAS})
),
ap AS (             -- aço da peça de projeto, por aço
    SELECT a.CODPECA, a.CODACO, SUM(ISNULL(a.PESO, 0)) AS PESO, SUM(ISNULL(a.PESO, 0) * ISNULL(a.QUANTIDADE, 0)) AS PESOQ,
           SUM(ISNULL(a.QUANTIDADE, 0) * ISNULL(a.COMPRIMENTO, 0)) AS COMPR, COUNT(*) AS POSICOES, SUM(ISNULL(a.QUANTIDADE, 0)) AS QTD
    FROM PJACOPECA a
    JOIN obras ob ON ob.CODOBRA = a.CODOBRA
    GROUP BY a.CODPECA, a.CODACO
),
lc AS (             -- quantidade de cada complemento por peça de projeto
    SELECT l.CODPECA, l.CODCOMPLEMENTO, SUM(ISNULL(l.QUANTIDADE, 0)) AS QTD
    FROM PJLISTACOMPLPECA l
    JOIN obras ob ON ob.CODOBRA = l.CODOBRA
    GROUP BY l.CODPECA, l.CODCOMPLEMENTO
    HAVING SUM(ISNULL(l.QUANTIDADE, 0)) <> 0
),
ac AS (             -- aço dos complementos da peça de projeto, por aço
    SELECT lc.CODPECA, x.CODACO, SUM(lc.QTD * ISNULL(x.PESO, 0)) AS PESO, SUM(lc.QTD * ISNULL(x.PESO, 0) * ISNULL(x.QUANTIDADE, 0)) AS PESOQ,
           SUM(lc.QTD * ISNULL(x.QUANTIDADE, 0) * ISNULL(x.COMPRIMENTO, 0)) AS COMPR, COUNT(*) AS POSICOES, SUM(lc.QTD * ISNULL(x.QUANTIDADE, 0)) AS QTD
    FROM lc
    JOIN PJACOCOMPLEMENTO x ON x.CODCOMPLEMENTO = lc.CODCOMPLEMENTO
    GROUP BY lc.CODPECA, x.CODACO
),
tudo AS (
    SELECT 'peca' AS ORIGEM, CODPECA, CODACO, PESO, PESOQ, COMPR, POSICOES, QTD FROM ap
    UNION ALL
    SELECT 'complemento', CODPECA, CODACO, PESO, PESOQ, COMPR, POSICOES, QTD FROM ac
)
SELECT
    rp.CODIGOCONTROLE                    AS [Código],
    LTRIM(RTRIM(ob.SIGLA))               AS [Sigla Obra],
    pp.NOMEPECA                          AS [Peça],
    t.ORIGEM                             AS [Origem],
    LTRIM(RTRIM(j.TIPOACO))              AS [Tipo aço],
    LTRIM(RTRIM(j.BITOLA))               AS [Bitola],
    LTRIM(RTRIM(j.PRODUTO))              AS [Produto],
    j.PROTENDIDA                         AS [Protendido],
    j.UNIDADE                            AS [Un],
    t.PESO                               AS [Peso (kg)],
    t.PESOQ                              AS [Peso x qtd],
    t.COMPR                              AS [Comprimento],
    t.POSICOES                           AS [Posições],
    t.QTD                                AS [Qtd],
    pp.PESOTOTALPECA                     AS [Peso total peça]
FROM PJREGPROJETO rp
JOIN obras ob    ON ob.CODOBRA = rp.CODOBRA
JOIN PPECAS pp   ON pp.CODPECA = rp.CODPECA
JOIN tudo t      ON t.CODPECA = pp.CODPECA
LEFT JOIN PJACO j ON j.CODACO = t.CODACO
WHERE ISNULL(rp.STATUS, '') <> 'D'
ORDER BY ob.SIGLA, pp.NOMEPECA, rp.CODIGOCONTROLE, t.ORIGEM, j.BITOLA;
