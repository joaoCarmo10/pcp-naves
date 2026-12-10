-- PCP Naves: complementos da peça (informações adicionais do cadastro de produtos do Plannix), direto do banco.
-- Uma linha por peça física (código de controle) e complemento; peça sem complemento sai uma vez, com o
-- complemento em branco (para a ficha saber que o Plannix não tem nada para ela).
-- De onde vem:
--   PJLISTACOMPLPECA   quantidade de cada complemento por peça de projeto (CODPECA)  -> as colunas do relatório
--   PJCOMPLEMENTOPECA  cadastro do complemento na obra: sigla, detalhe, material, dimensões, unidade
--   PJTIPOCOMPLEMENTO  família do complemento (consolo, neoprene, inserto...)
--   PPECAS             acabamento, concreto (fck de saque) e observação da peça
-- {SIGLAS} é trocado pelo script pela lista das obras ativas no app.
-- Versão 2 (30/11): também quantas listas, quantidade mínima/máxima por lista e unidades da peça. Conferir com o relatório de complementos do Plannix: complementos.bat.
-- Versão 3 (10/12): todas as características do cadastro do complemento (peso e volume unitários, códigos auxiliar e de terceiro,
--   aço, revisão e em que etapa é aplicado).
SET NOCOUNT ON;
SET TRANSACTION ISOLATION LEVEL READ UNCOMMITTED;

WITH obras AS (
    SELECT o.CODOBRA, o.SIGLA
    FROM POBRAS o
    WHERE LTRIM(RTRIM(o.SIGLA)) IN ({SIGLAS}) OR LTRIM(RTRIM(o.CODOBRAEXTERNO)) IN ({SIGLAS})
),
lc AS (             -- quantidade de cada complemento por peça de projeto
    SELECT l.CODPECA, l.CODCOMPLEMENTO,
           SUM(ISNULL(l.QUANTIDADE, 0)) AS QTD, SUM(ISNULL(l.PESO, 0)) AS PESO, COUNT(*) AS LINHAS,
           COUNT(DISTINCT l.CODLISTA) AS LISTAS, MIN(ISNULL(l.QUANTIDADE, 0)) AS QMIN, MAX(ISNULL(l.QUANTIDADE, 0)) AS QMAX
    FROM PJLISTACOMPLPECA l
    JOIN obras ob ON ob.CODOBRA = l.CODOBRA
    GROUP BY l.CODPECA, l.CODCOMPLEMENTO
    HAVING SUM(ISNULL(l.QUANTIDADE, 0)) <> 0
),
un AS (             -- unidades ativas de cada peça de projeto (para saber se a lista é por unidade ou do tipo todo)
    SELECT r.CODPECA, COUNT(*) AS UNIDADES
    FROM PJREGPROJETO r
    JOIN obras ob ON ob.CODOBRA = r.CODOBRA
    WHERE ISNULL(r.STATUS, '') <> 'D'
    GROUP BY r.CODPECA
)
SELECT
    rp.CODIGOCONTROLE                    AS [Código],
    LTRIM(RTRIM(ob.SIGLA))               AS [Sigla Obra],
    pp.NOMEPECA                          AS [Peça],
    LTRIM(RTRIM(e.NOMEETAPA))            AS [Etapa],
    LTRIM(RTRIM(tc.DESCRICAO))           AS [Tipo],
    LTRIM(RTRIM(c.SIGLA))                AS [Complemento],
    lc.QTD                               AS [Quantidade],
    ut.ABREVIATURA                       AS [Unidade],
    c.NUMDETALHE                         AS [Detalhe],
    c.TIPOMATERIAL                       AS [Material],
    c.DIMENSAOA                          AS [Dim A],
    c.DIMENSAOB                          AS [Dim B],
    c.DIMENSAOC                          AS [Dim C],
    lc.PESO                              AS [Peso (kg)],
    c.PESO                               AS [Peso un (kg)],
    c.VOLUME                             AS [Volume un],
    c.PESOTOTALACO                       AS [Aço un (kg)],
    LTRIM(RTRIM(c.CODIGOAUXILIAR))       AS [Código auxiliar],
    LTRIM(RTRIM(c.CODIGOTERCEIRO))       AS [Código terceiro],
    c.REVISAO                            AS [Revisão],
    c.ARMACAO                            AS [Na armação],
    c.CONCRETAGEM                        AS [Na concretagem],
    c.ACABAMENTO                         AS [No acabamento],
    lc.LINHAS                            AS [Linhas],
    lc.LISTAS                            AS [Listas],
    lc.QMIN                              AS [Qtd mín],
    lc.QMAX                              AS [Qtd máx],
    un.UNIDADES                          AS [Unidades],
    ac.NOME                              AS [Acabamento],
    cc.NOME                              AS [Concreto],
    cc.SAQUEFCK                          AS [fck Saque],
    pp.OBSERVACAO                        AS [Observação],
    pp.DETALHE                           AS [Detalhe Peça]
FROM PJREGPROJETO rp
JOIN obras ob                ON ob.CODOBRA = rp.CODOBRA
JOIN PPECAS pp               ON pp.CODPECA = rp.CODPECA
LEFT JOIN lc                 ON lc.CODPECA = pp.CODPECA
LEFT JOIN un                 ON un.CODPECA = pp.CODPECA
LEFT JOIN PJCOMPLEMENTOPECA c ON c.CODCOMPLEMENTO = lc.CODCOMPLEMENTO
LEFT JOIN PJTIPOCOMPLEMENTO tc ON tc.CODTIPO = c.CODTIPO
LEFT JOIN GUNIDADETIPO ut    ON ut.CODIGO = COALESCE(c.CODUNIDADETIPO, c.CODTIPOUNIDADE)
LEFT JOIN PACABAMENTO ac     ON ac.CODACABAMENTO = pp.CODTIPOACABAMENTO
LEFT JOIN PCARACTCONCRETO cc ON cc.CODCARACTCONCRETO = pp.CODCARACCONRETO
LEFT JOIN PETAPAS e          ON e.CODETAPA = COALESCE(rp.CODETAPA, pp.CODETAPA)
WHERE ISNULL(rp.STATUS, '') <> 'D'
ORDER BY ob.SIGLA, pp.NOMEPECA, rp.CODIGOCONTROLE, c.SIGLA;
