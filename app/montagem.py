"""Montagem: expedição e montagem de cada peça (Plannix, montagem.sql) e a planta de montagem com dependências.

Estágio de cada peça física: a fabricar -> programada -> no pátio (fabricada) -> carga programada -> expedida ->
na obra -> montada.

Dependências ("quem apoia em quem") deduzidas pela posição das etiquetas na planta:
- pilar: não depende de outra peça da planta;
- viga: os dois pilares mais próximos no alinhamento dela (um de cada lado);
- laje, escada, placa e o resto: as duas vigas do vão (uma de cada lado, no sentido do vão).
O sentido sai da etiqueta: texto em pé = peça na vertical. O PCP corrige o que sair errado (ligações manuais).
"""
from __future__ import annotations

import io
import re
from collections import defaultdict
from datetime import date, datetime

import pandas as pd
from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import Peca

ESTAGIOS = [  # chave, rótulo, cor
    ("FALTA", "A fabricar", "#b4b2a9"),
    ("BLOQ", "Bloqueada no Autodoc", "#7f7f7f"),
    ("PROG", "Programada", "#85b7eb"),
    ("PATIO", "No pátio", "#185fa5"),
    ("CARGA", "Carga programada", "#a68be0"),
    ("EXP", "Expedida", "#ef9f27"),
    ("OBRA", "Na obra, sem montar", "#3fb98f"),
    ("MONT", "Montada", "#3b6d11"),
]
ORDEM = {k: i for i, (k, _, _) in enumerate(ESTAGIOS)}
COR = {k: c for k, _, c in ESTAGIOS}
ROTULO = {k: r for k, r, _ in ESTAGIOS}


def _data(v) -> date | None:
    v = str(v or "").strip()
    if not v or v.lower() in ("nan", "none", "null"):
        return None
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(v[:19] if " " in v else v[:10], fmt).date()
        except ValueError:
            continue
    return None


def importar(db: Session, conteudo: bytes) -> dict:
    df = pd.read_csv(io.StringIO(conteudo.decode("latin-1")), sep="\t", dtype=str, keep_default_na=False, quoting=3)
    if "Código" not in df.columns:
        raise ValueError("Arquivo de montagem sem a coluna Código.")
    linhas = {str(r["Código"]).strip(): r for r in df.to_dict("records") if re.fullmatch(r"\d+", str(r["Código"]).strip())}
    n = {"pecas": 0, "carga": 0, "expedidas": 0, "na_obra": 0, "montadas": 0, "plano": 0}
    for p in db.scalars(select(Peca)):
        r = linhas.get(p.codigo)
        if r is None:
            novo = dict(data_carga=None, num_carga=None, data_expedida=None, data_descarga=None, data_montada=None,
                        montada=False, data_plano_montagem=None, ordem_montagem=None)
        else:
            mont = str(r.get("Montada", "")).strip() in ("1", "S", "True", "true") or bool(_data(r.get("Data montada")))
            ordem = str(r.get("Ordem montagem", "")).strip()
            novo = dict(data_carga=_data(r.get("Data carga")), num_carga=(str(r.get("Carga", "")).strip() or None),
                        data_expedida=_data(r.get("Data expedida")), data_descarga=_data(r.get("Data descarga")),
                        data_montada=_data(r.get("Data montada")), montada=mont, data_plano_montagem=_data(r.get("Data plano montagem")),
                        ordem_montagem=int(float(ordem)) if re.fullmatch(r"-?\d+(\.0+)?", ordem) else None)
            n["pecas"] += 1
            n["carga"] += bool(novo["data_carga"])
            n["expedidas"] += bool(novo["data_expedida"] or novo["data_descarga"] or mont)
            n["na_obra"] += bool(novo["data_descarga"] or mont)
            n["montadas"] += mont
            n["plano"] += bool(novo["data_plano_montagem"])
        for k, v in novo.items():
            if getattr(p, k) != v:
                setattr(p, k, v)
    db.commit()
    n["linhas"] = len(linhas)
    return n


def estagio(p: Peca | None, st_fab: str = "") -> str:
    """Estágio da peça física. st_fab: status de fabricação já calculado (FAB/PROG/ATRASO/FALTA/BLOQ)."""
    if p is None:
        return "FALTA"
    if p.montada or p.data_montada:
        return "MONT"
    if p.data_descarga:
        return "OBRA"
    if p.data_expedida:
        return "EXP"
    if p.fabricada:
        return "CARGA" if p.data_carga else "PATIO"
    if st_fab in ("PROG", "ATRASO"):
        return "PROG"
    if st_fab == "BLOQ":
        return "BLOQ"
    return "FALTA"


def funil(db: Session, obra_id: int) -> dict:
    """Quantas peças da obra em cada etapa, acumulado (fabricada inclui as que já saíram)."""
    ps = list(db.scalars(select(Peca).where(Peca.obra_id == obra_id)))
    tot = len(ps)
    fab = sum(1 for p in ps if p.fabricada)
    exp = sum(1 for p in ps if p.data_expedida or p.data_descarga or p.montada or p.data_montada)
    obra = sum(1 for p in ps if p.data_descarga or p.montada or p.data_montada)
    mont = sum(1 for p in ps if p.montada or p.data_montada)
    return {"total": tot, "fabricadas": fab, "patio": fab - exp, "expedidas": exp, "transito": exp - obra, "na_obra": obra - mont,
            "montadas": mont, "plano": sum(1 for p in ps if p.data_plano_montagem and not (p.montada or p.data_montada)), "tem_dados": any(p.data_carga or p.data_expedida or p.data_descarga or p.montada or p.data_plano_montagem
                                                for p in ps)}


# ---------------------------------------------------------------- dependências pela planta
def _tipo(produto: str) -> str:
    pr = (produto or "").upper()
    if "PILAR" in pr:
        return "pilar"
    if "VIGA" in pr:
        return "viga"
    return "apoiada"


def listas(marcas: list[dict]) -> set[int]:
    """Etiquetas que estão em quadros/listas da prancha (6+ nomes deitados empilhados na mesma coluna, passo curto),
    não na planta."""
    ordem = sorted(range(len(marcas)), key=lambda i: marcas[i]["x"])
    colunas, atual = [], []
    for i in ordem:                       # colunas: mesmo x (tolerância de 6 px)
        if atual and marcas[i]["x"] - marcas[atual[0]]["x"] > 6:
            colunas.append(atual)
            atual = []
        atual.append(i)
    if atual:
        colunas.append(atual)
    fora = set()
    for col in colunas:
        if len(col) < 6:
            continue
        col = sorted(col, key=lambda i: marcas[i]["y"])
        seq = [col[0]]
        for a, b in zip(col, col[1:]):    # trechos contínuos (passo de até 25 px)
            if marcas[b]["y"] - marcas[a]["y"] <= 25:
                seq.append(b)
                continue
            if len(seq) >= 6 and all(marcas[k]["w"] >= marcas[k]["h"] for k in seq):
                fora |= set(seq)
            seq = [b]
        if len(seq) >= 6 and all(marcas[k]["w"] >= marcas[k]["h"] for k in seq):
            fora |= set(seq)
    return fora


def deduzir(marcas: list[dict], produtos: dict[str, str]) -> dict[int, list[int]]:
    """marcas: [{x,y,w,h,p}] na tela (já sem as de quadros/listas). Devolve {índice: [índices de que depende]}."""
    pts = []
    for i, m in enumerate(marcas):
        cx, cy = m["x"] + m["w"] / 2, m["y"] + m["h"] / 2
        vert = m["h"] > 1.3 * m["w"]
        pts.append((i, cx, cy, vert, _tipo(produtos.get(m["p"], ""))))
    pil = [t for t in pts if t[4] == "pilar"]
    vig = [t for t in pts if t[4] == "viga"]
    # passo típico da grade: mediana da distância entre pilares vizinhos
    dist = sorted(min(((a[1] - b[1]) ** 2 + (a[2] - b[2]) ** 2) ** 0.5 for b in pil if b is not a) for a in pil) if len(pil) > 1 else []
    passo = dist[len(dist) // 2] if dist else 300.0
    tol = max(25.0, 0.35 * passo)

    def lados(c, cands, vert):
        """O mais próximo de cada lado no alinhamento (vertical: em cima/embaixo; horizontal: esquerda/direita)."""
        a, b = (2, 1) if vert else (1, 2)       # eixo do sentido, eixo transversal
        alin = [t for t in cands if abs(t[b] - c[b]) <= tol and t[0] != c[0]]
        antes = min((t for t in alin if t[a] < c[a]), key=lambda t: c[a] - t[a], default=None)
        depois = min((t for t in alin if t[a] > c[a]), key=lambda t: t[a] - c[a], default=None)
        return [t for t in (antes, depois) if t and abs(t[a] - c[a]) <= 2.2 * passo]

    dep: dict[int, list[int]] = {}
    ext: dict[int, tuple] = {}                  # trecho que a viga cobre (entre os pilares dela)
    folga = 0.15 * passo
    for v in vig:
        ps = lados(v, pil, v[3])
        dep[v[0]] = [t[0] for t in ps]
        if len(ps) == 2:
            k = 2 if v[3] else 1
            ext[v[0]] = (min(ps[0][k], ps[1][k]), max(ps[0][k], ps[1][k]))
    for t in pts:
        if t[4] != "apoiada":
            continue
        vert = t[3]                              # laje "em pé": vence o vão na vertical, apoia em vigas horizontais
        a, b = (2, 1) if vert else (1, 2)
        cruz = [v for v in vig if v[3] != vert]
        estrito = [v for v in cruz if v[0] in ext and ext[v[0]][0] <= t[b] <= ext[v[0]][1]]
        cobre = [v for v in cruz if v[0] in ext and ext[v[0]][0] - folga <= t[b] <= ext[v[0]][1] + folga]
        soltas = [v for v in cruz if v[0] not in ext and abs(v[b] - t[b]) <= 0.6 * passo]
        escolhidas = []
        for lado in (-1, 1):
            for grupo in (estrito, cobre, soltas):  # primeiro a viga que cobre o vão; sem ela, a mais próxima alinhada
                c = [v for v in grupo if (v[a] - t[a]) * lado > 0 and abs(v[a] - t[a]) <= 1.5 * passo]
                if c:
                    escolhidas.append(min(c, key=lambda v: abs(v[a] - t[a]))[0])
                    break
        dep[t[0]] = escolhidas
    return dep


def chave_marca(m: dict) -> str:
    return f"{m['p']}@{round(m['x'] / 10)},{round(m['y'] / 10)}"


def aplicar_ligacoes(marcas: list[dict], dep: dict[int, list[int]], ligacoes: dict | None) -> dict[int, list[int]]:
    """ligacoes: {"chave_da_peça": {"mais": [chaves], "menos": [chaves]}} (ajustes do PCP)."""
    if not ligacoes:
        return dep
    idx = {chave_marca(m): i for i, m in enumerate(marcas)}
    out = {i: list(v) for i, v in dep.items()}
    for k, aj in ligacoes.items():
        i = idx.get(k)
        if i is None:
            continue
        atual = set(out.get(i, []))
        atual |= {idx[c] for c in aj.get("mais", []) if c in idx}
        atual -= {idx[c] for c in aj.get("menos", []) if c in idx}
        out[i] = sorted(atual)
    return out


def analisar(marcas: list[dict], dep: dict[int, list[int]]) -> dict:
    """Frente de montagem, travadas e gargalos. marcas já com 'e' (estágio)."""
    filhos: dict[int, list[int]] = defaultdict(list)
    for i, ds in dep.items():
        for d in ds:
            filhos[d].append(i)

    def ok(i):
        return marcas[i]["e"] == "MONT"

    frente, travadas, chegar = [], [], []
    for i, m in enumerate(marcas):
        if m["e"] == "MONT":
            continue
        faltam = [d for d in dep.get(i, []) if not ok(d)]
        if m["e"] == "OBRA":
            (travadas if faltam else frente).append((i, faltam))
        elif not faltam:
            chegar.append((i, []))

    def desc(i):
        vist, pilha = set(), [i]
        while pilha:
            for f in filhos.get(pilha.pop(), []):
                if f not in vist:
                    vist.add(f)
                    pilha.append(f)
        return vist
    gar = []
    for i, m in enumerate(marcas):
        if m["e"] != "MONT" and filhos.get(i):
            pend = [f for f in desc(i) if marcas[f]["e"] != "MONT"]
            if pend:
                gar.append((i, len(pend)))
    gar.sort(key=lambda x: (-x[1], ORDEM.get(marcas[x[0]]["e"], 0)))
    return {"frente": frente, "travadas": travadas, "chegar": chegar, "gargalos": gar[:15], "filhos": filhos}


# ---------------------------------------------------------------- tela da planta de montagem
def tela(db: Session, p, caminho, zoom: float, atrib: list[dict]) -> dict:
    """Etiquetas da folha com estágio, dependências e análise. p: Planta; atrib: etiquetas da folha já com o código
    do Plannix (a mesma divisão de códigos entre folhas da tela de fabricação, sem repetir peça entre pavimentos).
    Dentro da folha, para cada nome, as peças mais avançadas na montagem ocupam as primeiras etiquetas (ordem de leitura)."""
    import pymupdf
    from .status import chave_natural, unidades_da_obra
    with pymupdf.open(caminho) as doc:
        pg = doc[0]
        mtx = pg.rotation_matrix * pymupdf.Matrix(zoom, zoom)
        brutas = []
        nomes_obra = set(db.scalars(select(Peca.peca).where(Peca.obra_id == p.obra_id)))
        for mk in atrib:
            if mk["t"] not in nomes_obra:       # texto da prancha que não é peça desta obra (cotas, detalhes, legendas)
                continue
            r = pymupdf.Rect(mk["r"]) * mtx
            brutas.append(dict(p=mk["t"], x=round(r.x0), y=round(r.y0), w=round(r.width), h=round(r.height), _cod=mk.get("cod")))
    lst = listas(brutas)
    codigos: dict[str, list[str]] = defaultdict(list)   # códigos da folha por nome (inclusive os das etiquetas de listas)
    for m in brutas:
        if m["_cod"]:
            codigos[m["p"]].append(m["_cod"])
    ms = [{k: v for k, v in m.items() if k != "_cod"} for i, m in enumerate(brutas) if i not in lst]
    unid = {u["cod"]: u for us in unidades_da_obra(db, p.obra_id, escopo=False).values() for u in us}
    pecas = {x.codigo: x for x in db.scalars(select(Peca).where(Peca.obra_id == p.obra_id))}
    produtos: dict[str, str] = {}
    for x in pecas.values():
        produtos.setdefault(x.peca, x.produto or "")
    por_nome: dict[str, list[int]] = defaultdict(list)
    for i, m in enumerate(ms):
        por_nome[m["p"]].append(i)
    for nome, idx in por_nome.items():
        est = sorted(((estagio(pecas.get(c), (unid.get(c) or {}).get("st", "")), c) for c in codigos.get(nome, [])),
                     key=lambda x: (-ORDEM[x[0]], x[1]))
        for k, i in enumerate(sorted(idx, key=lambda i: (round(ms[i]["y"] / 15), ms[i]["x"]))):
            if k < len(est):
                e, c = est[k]
                ms[i].update(e=e, cod=c, dica=_dica(nome, e, pecas.get(c), unid.get(c) or {"cod": c}))
            else:
                ms[i].update(e="SEM", cod=None, dica=f"{nome} · sem peça do Plannix para esta etiqueta")
    from . import qualidade as ql
    rej = ql.por_peca(db, p.obra_id)
    for m in ms:
        d = rej.get(m.get("cod") or "")
        m["rej"] = (2 if d["aberta"] else 1) if d else 0
        if d:
            m["dica"] += " · " + ql.texto(d)
    dep = deduzir(ms, produtos)
    for i, m in enumerate(ms):
        m["k"] = chave_marca(m)
        m["tipo"] = _tipo(produtos.get(m["p"], ""))
    dep0 = dep
    dep = aplicar_ligacoes(ms, dep, p.ligacoes)
    neutras = [m["e"] == "SEM" for m in ms]
    dep_ok = {i: [d for d in ds if not neutras[d]] for i, ds in dep.items()}
    vivas = [dict(m, e=("MONT" if m["e"] == "SEM" else m["e"])) for m in ms]     # sem peça: não trava ninguém
    an = analisar(vivas, dep_ok)
    an["frente"] = [x for x in an["frente"] if not neutras[x[0]]]
    an["chegar"] = [x for x in an["chegar"] if not neutras[x[0]]]
    cont: dict[str, int] = defaultdict(int)
    for m in ms:
        cont[m["e"]] += 1
        if m["rej"]:
            cont["REJ"] += 1
    return {"marcas": ms, "dep": {i: ds for i, ds in dep.items() if ds}, "dep0": dep0, "an": an, "cont": dict(cont),
            "listas": len(lst), "nomes": sorted(por_nome, key=chave_natural)}


def _dica(nome: str, e: str, pc: Peca | None, u: dict) -> str:
    t = f"{nome} · código {u['cod']} · {ROTULO[e].lower()}"
    if pc is not None:
        if e == "MONT" and pc.data_montada:
            t += f" em {pc.data_montada:%d/%m}"
        elif e == "OBRA" and pc.data_descarga:
            t += f" desde {pc.data_descarga:%d/%m}"
        elif e == "EXP" and pc.data_expedida:
            t += f" em {pc.data_expedida:%d/%m}"
        elif e == "CARGA" and pc.data_carga:
            t += f" para {pc.data_carga:%d/%m}" + (f" (carga {pc.num_carga})" if pc.num_carga else "")
        elif e == "PATIO" and pc.data_fabricacao:
            t += f" desde {pc.data_fabricacao:%d/%m}"
        if pc.data_plano_montagem and e != "MONT":
            t += f" · montagem prevista {pc.data_plano_montagem:%d/%m}"
    if e == "PROG" and u.get("data") and u.get("st") == "PROG":
        t += f" para {u['data']:%d/%m}"
    return t


def alternar_ligacao(ligacoes: dict | None, de: str, para: str, existe: bool, deduzida: bool) -> tuple[dict, str]:
    """Ajuste manual: se 'de' hoje depende de 'para', desliga; senão, liga.
    existe: a ligação vale hoje (com os ajustes); deduzida: a planta já dava essa ligação sem ajuste."""
    lig = {k: {"mais": list(v.get("mais", [])), "menos": list(v.get("menos", []))} for k, v in (ligacoes or {}).items()}
    aj = lig.setdefault(de, {"mais": [], "menos": []})
    aj["mais"] = [c for c in aj["mais"] if c != para]
    aj["menos"] = [c for c in aj["menos"] if c != para]
    if existe and deduzida:
        aj["menos"].append(para)
    elif not existe and not deduzida:
        aj["mais"].append(para)
    if not aj["mais"] and not aj["menos"]:
        lig.pop(de)
    return lig, ("desligada" if existe else "ligada")
