"""Estoque de materiais lido do Plannix (estoque.sql).

Entradas: o que o pessoal cadastra no Plannix (certificados de recebimento, com nota).
Saídas: o consumo teórico da produção, peça a peça: aço do cadastro de armação no mês do 1o corte e dobra da peça,
insumos do concreto pelo traço no mês do consumo. Por material, obra, seção, grupo e unidade.
O app guarda o arquivo como veio e monta o resumo na hora de mostrar; os filtros rodam na própria página."""
from __future__ import annotations

import io
import json
import re
from collections import Counter, defaultdict
from datetime import datetime

import pandas as pd
from sqlalchemy.orm import Session

from .models import Config


def _grava(db: Session, k: str, v: str) -> None:
    c = db.get(Config, k) or Config(chave=k)
    c.valor = v
    db.add(c)


def _cfg(db: Session, k: str) -> str:
    c = db.get(Config, k)
    return c.valor if c else ""


def _f(x) -> float:
    s = str(x if x is not None else "").strip().replace(",", ".")
    try:
        return float(s) if s not in ("", "None", "nan") else 0.0
    except ValueError:
        return 0.0


def _d(x) -> datetime | None:
    s = str(x or "").strip()
    for fmt, n in (("%Y-%m-%d %H:%M", 16), ("%Y-%m-%d", 10)):
        try:
            return datetime.strptime(s[:n], fmt)
        except ValueError:
            pass
    return None


def ler(conteudo: bytes) -> list[dict]:
    df = pd.read_csv(io.StringIO(conteudo.decode("latin-1")), sep="\t", dtype=str, keep_default_na=False, quoting=3)
    if "Fonte" not in df.columns:
        raise ValueError("Arquivo de estoque sem a coluna Fonte.")
    return [{k: str(v).strip() for k, v in r.items()} for r in df.to_dict("records")]


def importar(db: Session, conteudo: bytes) -> dict:
    linhas = ler(conteudo)
    _grava(db, "estoque_raw", conteudo.decode("latin-1"))
    return {"linhas": len(linhas), "por_fonte": dict(Counter(r["Fonte"] for r in linhas))}


# contagem física passada pelo estagiário em 09/12/2026, em kg; o 5,0 mm é CA-60 no Plannix. É o estoque de 09/12, não o de 14/11:
# com 14/11 o Ø25 ficaria negativo (consumiu 10,9 t sem entrada) e o CA-70 Ø20 bate com hoje (32 t - 1,5 t consumidas = 30,5 t, contado 29 t)
CONTAGEM_INICIAL = {"data": "2026-12-09", "quem": "estagiário (mensagem de 09/12)", "itens": {
    "CA-50 Ø25,0": 6000, "CA-50 Ø20,0": 24000, "CA-50 Ø16,0": 36000, "CA-50 Ø12,5": 54000, "CA-50 Ø10,0": 74000,
    "CA-50 Ø8,0": 16000, "CA-50 Ø6,3": 12000, "CA-60 Ø5,0": 3000, "CA-70 Ø20,0": 29000, "CA-70 Ø16,0": 20000}}


def contagem(db: Session) -> dict:
    v = _cfg(db, "estoque_contagem")
    return json.loads(v) if v else CONTAGEM_INICIAL


def gravar_contagem(db: Session, data: str, itens: dict, quem: str) -> None:
    _grava(db, "estoque_contagem", json.dumps({"data": data, "quem": quem, "itens": itens}, ensure_ascii=False))


def info(db: Session) -> dict | None:
    return json.loads(_cfg(db, "estoque_banco") or "null")


# ------------------------------------------------------------------ nomes dos materiais
def _bitola(b: str) -> str:
    b = (b or "").strip().replace(",", ".")
    try:
        return f"Ø{float(b):.1f}".replace(".", ",")
    except ValueError:
        return b


def _tipo_aco(t: str) -> str:
    t = re.sub(r"\s+", "", (t or "").upper())
    return re.sub(r"^(CA|CP)(\d)", r"\1-\2", t)


def _aco(tipo: str, bitola: str) -> tuple[str, str] | None:
    if not (tipo or bitola):
        return None
    t = _tipo_aco(tipo) or "Aço"
    return t, f"{t} {_bitola(bitola)}".strip()


def _insumo(nome: str) -> tuple[str, str] | None:
    n = (nome or "").strip()
    return ("Concreto", n[:1].upper() + n[1:]) if n else None


def _mat_qd(r: dict) -> tuple[str, str] | None:
    """Material pelo cadastro do certificado (QDTIPOMATERIAL): aço (PJACO) ou insumo do concreto."""
    return _aco(r.get("QD tipo aço"), r.get("QD bitola")) or _insumo(r.get("QD concreto"))


def _mat_direto(r: dict) -> tuple[str, str] | None:
    """Material pelo código direto: aço (PJACO) ou insumo do concreto (GTABDINAMTRACO)."""
    if (r.get("Tipo material") or "").upper().startswith("C"):
        return _insumo(r.get("Insumo")) or _aco(r.get("Aço tipo"), r.get("Aço bitola"))
    return _aco(r.get("Aço tipo"), r.get("Aço bitola")) or _insumo(r.get("Insumo"))


def _sem_nome(r: dict) -> tuple[str, str]:
    t = (r.get("Tipo material") or "").upper()[:1]
    return ("Aço" if t == "A" else "Concreto" if t == "C" else "Outros",
            f"material {r.get('Tipo material', '')} {r.get('Cod material', '')}".strip())


AJUSTE = re.compile(r"ajuste|zerar|contagem|invent", re.I)


def _sinal(mov: str) -> int:
    m = (mov or "").strip().upper()
    if m[:1] in ("E", "+") or m.startswith("ENT"):
        return 1
    if m[:1] in ("S", "B", "-") or m.startswith("SAI"):
        return -1
    return 0


def _ordem_nome(nome: str) -> tuple[str, str]:
    """('CA-50', 'CA-50 Ø10,0') a partir do nome mostrado; insumo do concreto sem bitola."""
    t = nome.split(" ")[0]
    return (t, nome) if re.match(r"^(CA|CP)-", t) else ("Concreto", nome)


def _ordem(tipo: str, nome: str):
    g = {"CA-50": 0, "CA-60": 1, "CA-70": 2}.get(tipo, 3 if tipo.startswith("CA") else 4 if tipo.startswith("CP") else 5 if tipo == "Concreto" else 6)
    mb = re.search(r"Ø(\d+),(\d)", nome)
    return (g, tipo, float(f"{mb.group(1)}.{mb.group(2)}") if mb else 999, nome)


# ------------------------------------------------------------------ resumo para a página
def resumo(db: Session) -> dict | None:
    raw = _cfg(db, "estoque_raw")
    if not raw:
        return None
    linhas = ler(raw.encode("latin-1"))
    por = defaultdict(list)
    for r in linhas:
        por[r["Fonte"]].append(r)
    diag: dict = {"por_fonte": {k: len(v) for k, v in por.items()}}

    # código de material dos movimentos/saldos: pelo cadastro do certificado (QD) ou direto? confere com os certificados
    cert = {r["Certificado"]: r for r in por["CERT"] if r.get("Certificado")}
    votos = Counter()
    for r in por["MOV"]:
        c = cert.get(r.get("Certificado", ""))
        if c and r["Cod material"] == c["Cod material"]:
            votos["QD"] += 1
        if c and _mat_direto(r) and _mat_direto(r) == _mat_qd(c):
            votos["DIRETO"] += 1
    if votos:
        via = votos.most_common(1)[0][0]
    else:
        via = "QD" if sum(1 for r in por["MOV"] + por["SALDO"] if _mat_qd(r)) >= sum(1 for r in por["MOV"] + por["SALDO"] if _mat_direto(r)) else "DIRETO"
    diag.update(via=via, votos=dict(votos))

    def mat_mov(r):
        a, b = (_mat_qd(r), _mat_direto(r)) if via == "QD" else (_mat_direto(r), _mat_qd(r))
        return a or b or _sem_nome(r)

    # peso do aço das saídas: soma das posições (peso) ou peso x quantidade, o que bater com o peso de aço das peças
    chk = [sum(_f(r.get(k)) for r in por["CHK"]) for k in ("Qtde", "V1", "V2")]
    col_aco = "V2" if chk[2] > 0 and abs(chk[1] - chk[2]) < abs(chk[0] - chk[2]) else "Qtde"
    diag["peso_aco"] = {"posicoes": round(chk[0]), "posicoes_x_qtd": round(chk[1]), "peso_aco_pecas": round(chk[2]),
                        "usado": "peso × quantidade" if col_aco == "V2" else "peso das posições"}

    mats: dict[tuple, int] = {}
    lista: list[list] = []

    def idx(m: tuple[str, str]) -> int:
        if m not in mats:
            mats[m] = len(lista)
            lista.append([m[0], m[1]])
        return mats[m]

    # entradas: o que foi lançado como entrada no estoque do Plannix (FBMOVIMENTOESTOQUE "E"); o certificado é só a rastreabilidade
    # do lote e já vem ligado ao movimento. Saídas lançadas à mão ("S") entram junto das saídas da produção.
    entradas, movs, saidas, certs = [], [], [], []
    for r in por["CERT"]:
        d = _d(r.get("Data"))
        certs.append([idx(_mat_qd(r) or _sem_nome(r)), d.strftime("%Y-%m-%d") if d else "", _f(r.get("Qtde")), r.get("Nota", ""),
                      r.get("Certificado", ""), r.get("Unidade", ""), r.get("Mov", "")])
    inicio: dict[int, str] = {}
    for r in por["MOV"]:
        d, s_ = _d(r.get("Data")), _sinal(r.get("Mov"))
        i, q, dd = idx(mat_mov(r)), _f(r.get("Qtde")), (d.strftime("%Y-%m-%d") if d else "")
        movs.append([i, dd, q * (s_ or 1), r.get("Mov", ""), r.get("Unidade", ""), r.get("Obra", "")])
        if s_ >= 0:
            entradas.append([i, dd, q, r.get("Nota", ""), r.get("Certificado", ""), r.get("Unidade", ""), r.get("Obs", "")])
            if dd and (i not in inicio or dd < inicio[i]):
                inicio[i] = dd
        else:
            saidas.append([i, dd, "(saída lançada no estoque)", "(saída lançada)", "", r.get("Unidade") or "", round(abs(q), 3), 0])
    saldo = {}
    for r in por["SALDO"]:
        i, d = idx(mat_mov(r)), _d(r.get("Data"))
        if d and (i not in saldo or d >= saldo[i][0]):
            saldo[i] = (d, _f(r.get("Qtde")))
    minmax = {idx(mat_mov(r)): [_f(r.get("V1")), _f(r.get("V2"))] for r in por["MINMAX"]}
    sem_traco = 0
    for r in por["SAIDA"]:
        if (r.get("Tipo material") or "").upper() == "A":
            # peso de aço: col_aco vem do CHK ("Qtde" = posições, "V2" = posições x qtd); nas saídas V2 é peso x qtd
            m, q = _aco(r.get("Aço tipo"), r.get("Aço bitola")) or _sem_nome(r), _f(r.get("V2" if col_aco == "V2" else "Qtde"))
        else:
            sem = r.get("Mov") == "0"
            sem_traco += sem
            m = _insumo(r.get("Insumo")) or (_aco(r.get("Aço tipo"), r.get("Aço bitola")) if sem else None) or _sem_nome(r)
            q = _f(r.get("Qtde"))
        if not q:
            continue
        saidas.append([idx(m), (r.get("Chave") or "")[:10], r.get("Obra") or "(sem obra)", r.get("Seção") or "(sem seção)",
                       r.get("Grupo") or "", r.get("Unidade") or "", round(q, 3), int(_f(r.get("N")))])
    # material sem nenhuma entrada: as saídas contam a partir do início do controle da classe (aço ou concreto)
    classe = lambda i: "C" if lista[i][0] == "Concreto" else "A"
    ini_cl: dict[str, str] = {}
    for i, d in inicio.items():
        if classe(i) not in ini_cl or d < ini_cl[classe(i)]:
            ini_cl[classe(i)] = d
    sem_ent = {}
    for sd in saidas:
        i = sd[0]
        if i not in inicio and classe(i) in ini_cl:
            sem_ent[i] = ini_cl[classe(i)]
    diag["inicio_classe"] = ini_cl
    # inventário: o último ajuste de estoque de cada material vale como estoque contado naquele dia
    ajuste: dict[int, list] = {}
    for e in entradas:
        if AJUSTE.search(e[6] or "") and e[1]:
            a = ajuste.get(e[0])
            if not a or e[1] > a[0]:
                ajuste[e[0]] = [e[1], e[2]]
            elif e[1] == a[0]:
                a[1] += e[2]
    diag["insumo_sem_traco"] = sem_traco
    diag["tipo_material"] = {f: dict(Counter(r.get("Tipo material", "") or "(vazio)" for r in por[f])) for f in ("CERT", "MOV", "SALDO", "SAIDA")}
    diag["mov_codigos"] = dict(Counter(r.get("Mov", "") or "(vazio)" for r in por["MOV"]))
    datas = sorted(e[1] for e in entradas if e[1])
    diag["certificados"] = len(certs)
    diag["primeira_entrada"] = datas[0] if datas else ""
    diag["chk"] = [[r.get("Chave"), _f(r.get("Qtde")), _f(r.get("V1")), _f(r.get("V2")), int(_f(r.get("N")))] for r in por["CHK"]]

    # contagem física do inventário: por nome do material
    cont = contagem(db)
    cont_idx = {idx(_ordem_nome(n)): kg for n, kg in cont.get("itens", {}).items()}
    # ajuste que foi a 1a entrada do material (nada antes): aí o ajuste é a própria contagem
    ajuste_eh_contagem = sorted(i for i, a in ajuste.items() if inicio.get(i) == a[0])
    try:
        realizar = a_realizar(db, idx)
    except Exception as e:
        realizar = {"linhas": [], "erro": str(e)[:200]}
    try:
        prev = previsto(db, lista, idx)
    except Exception as e:      # planejamento estranho não derruba a tela de estoque
        prev = {"linhas": [], "ate": "", "erro": str(e)[:200]}
    ordem = sorted(range(len(lista)), key=lambda i: _ordem(*lista[i]))
    nomes = {r.get("Obra"): r.get("Nome obra") for r in por["SAIDA"] if r.get("Obra") and r.get("Nome obra")}
    return {"mats": lista, "ordem": ordem, "entradas": entradas, "movs": movs, "saidas": saidas, "inicio": {**sem_ent, **inicio}, "sem_entrada": sorted(sem_ent), "ajuste": ajuste,
            "previsto": prev, "realizar": realizar, "contagem": {"data": cont.get("data", ""), "quem": cont.get("quem", ""), "kg": cont_idx}, "aj_cont": ajuste_eh_contagem,
            "saldo": {i: [d.strftime("%Y-%m-%d"), v] for i, (d, v) in saldo.items()}, "minmax": minmax,
            "obras": nomes, "diag": diag, "hoje": datetime.now().strftime("%Y-%m")}


# ------------------------------------------------------------------ consumo previsto pelo planejamento oficial
def previsto(db: Session, mats: list, idx_de) -> dict:
    """Aço das peças do planejamento oficial que ainda não passaram no corte e dobra (o que já foi cortado já saiu do
    estoque: está na contagem ou nas saídas). Inclui as atrasadas do plano. Uma linha por material, dia do plano, obra e
    seção, com kg e peças. Peça sem cadastro de aço no Plannix (ou lote sem código) fica de fora e é contada à parte."""
    from sqlalchemy import select
    from .models import AcoPeca, EtapaBip, ItemProg, Peca
    from .programacao import revisao_atual
    rev = revisao_atual(db)
    if not rev:
        return {"linhas": [], "ate": "", "sem_aco": 0, "sem_codigo": 0, "pecas": 0}
    from datetime import date, timedelta
    corte = date.today() - timedelta(days=14)      # atrasada de até 2 semanas ainda vai ser feita; mais antiga é resto de plano velho
    itens = list(db.scalars(select(ItemProg).where(ItemProg.revisao_id == rev.id, ItemProg.data >= corte).order_by(ItemProg.data)))
    vistos: set[str] = set()
    cods = {i.codigo for i in itens if i.codigo}
    pecas = {p.codigo: p for p in db.scalars(select(Peca).where(Peca.codigo.in_(cods or {""})))}
    cortadas = set(db.scalars(select(EtapaBip.codigo).where(EtapaBip.codigo.in_(cods or {""}), EtapaBip.etapa == "CORTEDOBRA")))
    aco = {a.codigo: a for a in db.scalars(select(AcoPeca).where(AcoPeca.codigo.in_(cods or {""})))}
    agg: dict[tuple, list] = {}
    sem_aco = sem_cod = n = 0
    ate = ""
    for i in itens:
        if not i.codigo:
            sem_cod += i.qtd or 1
            continue
        if i.codigo in vistos:
            continue
        vistos.add(i.codigo)
        p = pecas.get(i.codigo)
        if i.codigo in cortadas or (p and (p.fabricada or p.hora_corte_dobra)):
            continue
        a = aco.get(i.codigo)
        if not a or not a.itens:
            sem_aco += 1
            continue
        n += 1
        d = i.data.strftime("%Y-%m-%d")
        ate = max(ate, d)
        sec = (p.secao if p and p.secao else i.secao) or "(sem seção)"
        for it in a.itens:
            kg = _f(it.get("kg"))
            if not kg:
                continue
            m = _aco(it.get("tipo"), it.get("bitola"))
            if not m:
                continue
            k = (idx_de(m), d, a.sigla or i.obra, sec)
            x = agg.setdefault(k, [0.0, set()])
            x[0] += kg
            x[1].add(i.codigo)
    linhas = [[k[0], k[1], k[2], k[3], round(v[0], 2), len(v[1])] for k, v in agg.items()]
    return {"linhas": linhas, "ate": ate, "sem_aco": sem_aco, "sem_codigo": sem_cod, "pecas": n, "revisao": rev.nome, "desde": corte.strftime("%Y-%m-%d")}


def a_realizar(db: Session, idx_de) -> dict:
    """Aço de todas as peças das obras ativas que ainda não passaram no corte e dobra (nem foram fabricadas): é o aço
    que ainda vai sair do estoque para terminar as obras. Por material e obra, com kg e peças."""
    from sqlalchemy import select
    from .models import AcoPeca, EtapaBip, Obra, Peca
    obras = {o.id: o for o in db.scalars(select(Obra).where(Obra.ativa.is_(True)))}
    pecas = list(db.scalars(select(Peca).where(Peca.obra_id.in_(list(obras) or [0]), Peca.fabricada.is_not(True),
                                               Peca.hora_corte_dobra.is_(None))))
    cods = [p.codigo for p in pecas]
    cortadas: set = set()
    aco: dict = {}
    for i in range(0, len(cods), 900):
        bloco = cods[i:i + 900]
        cortadas |= set(db.scalars(select(EtapaBip.codigo).where(EtapaBip.codigo.in_(bloco), EtapaBip.etapa == "CORTEDOBRA")))
        aco.update({a.codigo: a for a in db.scalars(select(AcoPeca).where(AcoPeca.codigo.in_(bloco)))})
    agg: dict[tuple, list] = {}
    sem = defaultdict(int)
    n = 0
    for p in pecas:
        if p.codigo in cortadas:
            continue
        a = aco.get(p.codigo)
        ob = (a.sigla if a and a.sigla else "") or (obras[p.obra_id].sigla if obras.get(p.obra_id) else "") or ""
        if not a or not a.itens:
            sem[obras[p.obra_id].nome if obras.get(p.obra_id) else "?"] += 1
            continue
        n += 1
        for it in a.itens:
            kg = _f(it.get("kg"))
            m = _aco(it.get("tipo"), it.get("bitola")) if kg else None
            if not m:
                continue
            x = agg.setdefault((idx_de(m), ob), [0.0, set()])
            x[0] += kg
            x[1].add(p.codigo)
    return {"linhas": [[k[0], k[1], round(v[0], 2), len(v[1])] for k, v in agg.items()], "pecas": n, "sem_aco": dict(sem),
            "obras": sorted(o.nome for o in obras.values())}
