"""Acessórios (complementos das peças): estoque, entradas, contagens, baixas para a produção e necessidade.

- Necessidade: o que as peças pedem pela ficha (complementos do Plannix por unidade, itens a mais e ajustes do PCP),
  sem armação, aço e concreto. Esta semana e próxima pela programação; o resto pelas peças ainda não fabricadas das
  obras ativas.
- Estoque: a última contagem vale como saldo; entradas somam, baixas tiram. Sem contagem, o saldo não é confiável.
- Baixa: direta, por peça (o app sugere o que o projeto pede) ou avulsa. Baixado x projeto mostra desvio e perda.
"""
from __future__ import annotations

import re
import time
import uuid
from collections import defaultdict
from datetime import date, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from . import cadastro as cad
from . import ficha as fch
from .models import Acessorio, ComplementoPeca, FichaFab, ItemProg, MovAcessorio, Obra, Peca

FORA = {"Armação", "Aço", "Concreto", "Consolo"}   # consolo é concreto da própria peça, não vai para estoque
# características do cadastro do complemento no Plannix (o que vier na ficha da peça)
CARAC = ("tipo", "det", "a", "b", "c", "peso_un", "vol_un", "aco_un", "cod_aux", "cod_terc", "etapa", "rev")
TIPOS = {"contagem": "Contagem", "entrada": "Entrada", "baixa": "Baixa", "ajuste": "Ajuste"}


def _limpo(t: str) -> str:
    return re.sub(r"\s+", " ", (t or "").strip()).upper()


def chave_item(fam: str, nome: str, un: str, dim: str = "", mat: str = "") -> str:
    """Identidade do acessório: família, sigla, unidade, medidas e material (a mesma sigla em obras diferentes pode
    ser outra peça; medidas iguais com sigla igual são o mesmo item)."""
    return f"{fam}::{fch.nome_item(nome).upper()}::{un or 'un'}::{_limpo(dim)}::{_limpo(mat)}"


def itens_da_peca(db: Session, p: Peca, c=None, d: dict | None = None, comp=False, tipo_f=False) -> list[dict]:
    """Acessórios de uma unidade (como na ficha), só os com quantidade, com medidas e material do cadastro."""
    if comp is False:
        comp = db.get(ComplementoPeca, p.codigo)
    dets = (comp.detalhes or {}) if comp else {}
    out = []
    for fam, its, _ in fch.grupos_da_peca(db, p, c, d, comp, com_armacao=False, tipo_f=tipo_f):
        if fam in FORA:
            continue
        for x in its:
            q = x["efetivo"]
            if q:
                un = x.get("un") or "un"
                dt = dets.get(x["chave"]) or {}
                dim, mat = str(dt.get("dim") or ""), str(dt.get("mat") or "")
                car = {k: dt[k] for k in CARAC if dt.get(k) not in (None, "")}
                if "peso_un" not in car and dt.get("peso") and q:      # import antigo: peso total do item na peça
                    car["peso_un"] = round(float(dt["peso"]) / float(q), 3)
                out.append({"chave": chave_item(fam, x["nome"], un, dim, mat), "familia": fam, "nome": fch.nome_item(x["nome"]), "un": un,
                            "dim": dim, "mat": mat, "qtd": float(q), "desc": x.get("desc", ""), "carac": car})
    return out


# ---------------------------------------------------------------- necessidade
_cache: dict = {}


def _assinatura(db: Session) -> tuple:
    return (db.scalar(select(func.max(Peca.atualizada_em))), db.scalar(select(func.max(ComplementoPeca.atualizado_em))),
            db.scalar(select(func.count(FichaFab.codigo))), db.scalar(select(func.max(FichaFab.atualizado_em))) if hasattr(FichaFab, "atualizado_em") else 0,
            tuple(db.scalars(select(Obra.id).where(Obra.ativa.is_(True)).order_by(Obra.id))))


def por_obra(db: Session) -> dict:
    """Acessórios de todas as peças das obras ativas: {"itens": {chave: {familia, nome, un, dim, mat, obras: {obra:
    {projeto, feito, pecas: {nome: {por_un, n, feitas, q, qf}}}}}}, "obras": {obra: {pecas, feitas, itens}}}.
    Guardado em memória até mudar a base (peças, complementos ou fichas)."""
    ass = _assinatura(db)
    if _cache.get("ass") == ass and time.time() - _cache.get("t", 0) < 3600:
        return _cache["r"]
    obras = {o.id: o for o in db.scalars(select(Obra).where(Obra.ativa.is_(True)))}
    pecas = list(db.scalars(select(Peca).where(Peca.obra_id.in_(list(obras) or [0]))))
    comps = {c.codigo: c for c in db.scalars(select(ComplementoPeca).where(ComplementoPeca.codigo.in_([p.codigo for p in pecas] or [""])))}
    fichas = {f.codigo: f for f in db.scalars(select(FichaFab))}
    idx = cad.indice(db, list(obras))
    r: dict = {}
    resumo: dict = {}
    for p in pecas:
        f = fichas.get(p.codigo)
        its = itens_da_peca(db, p, cad.de_peca(idx, p), dict(f.dados) if f else {}, comps.get(p.codigo), tipo_f=fichas.get(fch.chave_tipo(p)))
        nome_ob = obras[p.obra_id].nome
        if its:
            ro = resumo.setdefault(nome_ob, {"obra_id": p.obra_id, "pecas": 0, "feitas": 0, "itens": set()})
            ro["pecas"] += 1
            ro["feitas"] += bool(p.fabricada)
        for it in its:
            m = r.setdefault(it["chave"], {**{k: it[k] for k in ("familia", "nome", "un", "dim", "mat")}, "obras": {}, "carac": {}})
            for k, v in (it.get("carac") or {}).items():
                m["carac"].setdefault(k, v)
            o = m["obras"].setdefault(nome_ob, {"projeto": 0.0, "feito": 0.0, "obra_id": p.obra_id, "pecas": {}})
            o["projeto"] += it["qtd"]
            pc = o["pecas"].setdefault(p.peca, {"por_un": it["qtd"], "n": 0, "feitas": 0, "q": 0.0, "qf": 0.0, "produto": p.produto or ""})
            pc["n"] += 1
            pc["q"] += it["qtd"]
            if p.fabricada:
                o["feito"] += it["qtd"]
                pc["feitas"] += 1
                pc["qf"] += it["qtd"]
            resumo[nome_ob]["itens"].add(it["chave"])
    r = {"itens": r, "obras": resumo}
    _cache.update(ass=ass, t=time.time(), r=r)
    return r


def semanas(hoje: date) -> tuple[date, date, date, date]:
    """Esta semana (hoje até sábado; no domingo, a semana que começa) e a próxima (segunda a sábado)."""
    if hoje.weekday() == 6:
        hoje = hoje + timedelta(days=1)
    sab = hoje + timedelta(days=5 - hoje.weekday())
    seg_p = sab + timedelta(days=2)
    return hoje, sab, seg_p, seg_p + timedelta(days=5)


def programada(db: Session, rev, de: date, ate: date) -> dict:
    """{chave: {total, familia, nome, un, dim, mat, obras: {obra: q}}} das peças programadas (a fazer) no período.
    Mesma regra da programação de materiais: peça fabricada fica fora e a mesma unidade em dois dias conta uma vez."""
    if not rev:
        return {}
    its = list(db.scalars(select(ItemProg).where(ItemProg.revisao_id == rev.id, ItemProg.data >= de, ItemProg.data <= ate)
                          .order_by(ItemProg.data)))
    cods = list({i.codigo for i in its if i.codigo})
    pecas = {p.codigo: p for p in db.scalars(select(Peca).where(Peca.codigo.in_(cods or [""])))}
    comps = {c.codigo: c for c in db.scalars(select(ComplementoPeca).where(ComplementoPeca.codigo.in_(cods or [""])))}
    fichas = {f.codigo: f for f in db.scalars(select(FichaFab))}
    idx = cad.indice(db)
    out: dict = {}
    vistos: set = set()
    for i in its:
        p = pecas.get(i.codigo or "")
        if not p or p.fabricada or p.codigo in vistos:
            continue
        vistos.add(p.codigo)
        n = i.qtd or 1
        f = fichas.get(p.codigo)
        ob = p.obra.nome if p.obra else (i.obra or "")
        for it in itens_da_peca(db, p, cad.de_peca(idx, p), dict(f.dados) if f else {}, comps.get(p.codigo), tipo_f=fichas.get(fch.chave_tipo(p))):
            x = out.setdefault(it["chave"], {"total": 0.0, **{k: it[k] for k in ("familia", "nome", "un", "dim", "mat")}, "obras": {}})
            x["total"] += it["qtd"] * n
            x["obras"][ob] = x["obras"].get(ob, 0) + it["qtd"] * n
    return out


# ---------------------------------------------------------------- estoque
def saldos(db: Session) -> dict[int, dict]:
    """Saldo de cada acessório: última contagem + entradas - baixas (+ ajustes) depois dela."""
    out: dict[int, dict] = {}
    for m in db.scalars(select(MovAcessorio).order_by(MovAcessorio.quando, MovAcessorio.id)):
        s = out.setdefault(m.acessorio_id, {"saldo": 0.0, "contagem": None, "entradas": 0.0, "baixas": 0.0, "ultimo": None})
        if m.tipo == "contagem":
            s.update(saldo=m.qtd, contagem=m.quando, entradas=0.0, baixas=0.0)
        elif m.tipo == "entrada":
            s["saldo"] += m.qtd
            s["entradas"] += m.qtd
        elif m.tipo == "baixa":
            s["saldo"] -= m.qtd
            s["baixas"] += m.qtd
        elif m.tipo == "ajuste":
            s["saldo"] += m.qtd
        s["ultimo"] = m.quando
    return out


def garantir(db: Session, itens: dict) -> dict[str, Acessorio]:
    """Cria no catálogo os acessórios que aparecem nas peças. itens: {chave: {familia, nome, un, dim, mat}}.
    Tira do catálogo os da versão sem medidas (chave antiga) que nunca tiveram movimento."""
    cat = {a.chave: a for a in db.scalars(select(Acessorio))}
    novos = False
    for k, a in list(cat.items()):
        if k.count("::") < 4 and not db.scalar(select(MovAcessorio.id).where(MovAcessorio.acessorio_id == a.id).limit(1)):
            db.delete(a)
            del cat[k]
            novos = True
    for k, v in itens.items():
        if k not in cat:
            cat[k] = Acessorio(chave=k[:200], nome=v["nome"][:160], familia=v["familia"][:60], un=(v["un"] or "un")[:20],
                               dim=(v.get("dim") or "")[:80], mat=(v.get("mat") or "")[:80])
            db.add(cat[k])
            novos = True
    if novos:
        db.commit()
    return cat


def necessidades(db: Session, hoje: date) -> dict:
    """Programado esta semana (programação vigente) e na próxima (quadro virtual, ou a vigente se não houver)."""
    from . import programacao as pg
    from . import semana as sm
    d0, d1, p0, p1 = semanas(hoje)
    rev = pg.revisao_atual(db)
    try:
        v = sm.gerar(db, hoje)
    except Exception:
        v = None
    return {"esta": programada(db, rev, d0, d1), "prox": programada(db, v if v and v.inicio <= p0 <= v.fim else rev, p0, p1),
            "semana": (d0, d1), "proxsem": (p0, p1), "rev": rev}


def painel(db: Session, hoje: date) -> dict:
    nc = necessidades(db, hoje)
    esta, prox, rev = nc["esta"], nc["prox"], nc["rev"]
    (d0, d1), (p0, p1) = nc["semana"], nc["proxsem"]
    obras = por_obra(db)["itens"]
    info = {**{k: v for k, v in obras.items()}, **{k: v for k, v in esta.items() if k not in obras}, **{k: v for k, v in prox.items() if k not in obras}}
    cat = garantir(db, info)
    sal = saldos(db)
    linhas = []
    for k, a in cat.items():
        if a.familia in FORA:
            continue
        ob = obras.get(k, {}).get("obras", {})
        pend = sum(o["projeto"] - o["feito"] for o in ob.values())
        e, pr = esta.get(k, {}).get("total", 0.0), prox.get(k, {}).get("total", 0.0)
        resto = max(0.0, pend - e - pr)
        s = sal.get(a.id)
        if not (pend or e or pr or s):
            continue
        saldo = s["saldo"] if s and s["contagem"] else None
        if saldo is None:
            sit, cls, falta = "sem contagem", "neutro", None
        elif saldo < e:
            sit, cls, falta = f"falta {fmt(e - saldo)} esta semana", "falta", e - saldo
        elif saldo < e + pr:
            sit, cls, falta = f"falta {fmt(e + pr - saldo)} na próxima", "atencao", e + pr - saldo
        elif a.minimo and saldo < a.minimo:
            sit, cls, falta = "abaixo do mínimo", "atencao", None
        else:
            sem = (e + pr) / 2
            sit, cls, falta = (f"cobre {min(99, int(saldo // sem)) if sem else '+'} sem." if sem else "sem uso programado"), "ok", None
        linhas.append({"a": a, "saldo": saldo, "saldo_sem_contagem": (s["saldo"] if s and not s["contagem"] else None),
                       "esta": e, "prox": pr, "resto": resto, "pend": pend, "sit": sit, "cls": cls, "falta": falta,
                       "contagem": s["contagem"] if s else None, "obras_esta": esta.get(k, {}).get("obras", {})})
    ordem = {"falta": 0, "atencao": 1, "neutro": 2, "ok": 3}
    linhas.sort(key=lambda l: (ordem[l["cls"]], -(l["esta"] + l["prox"]), l["a"].familia, fch.chave_nat(l["a"].nome), l["a"].dim))
    desde = datetime.combine(hoje - timedelta(days=30), datetime.min.time())
    bx = list(db.scalars(select(MovAcessorio).where(MovAcessorio.tipo == "baixa", MovAcessorio.quando >= desde,
                                                    MovAcessorio.projeto.is_not(None))))
    proj = sum(m.projeto for m in bx)
    desvio = (sum(m.qtd for m in bx) - proj) / proj if proj else None
    ultima = db.scalar(select(func.max(MovAcessorio.quando)).where(MovAcessorio.tipo == "contagem"))
    hoje0 = datetime.combine(hoje, datetime.min.time())
    baixas_hoje = db.scalar(select(func.count(func.distinct(MovAcessorio.lote))).where(MovAcessorio.tipo == "baixa", MovAcessorio.quando >= hoje0)) or 0
    return {"linhas": linhas, "semana": (d0, d1), "prox": (p0, p1), "desvio": desvio, "ultima": ultima, "baixas_hoje": baixas_hoje,
            "falta_esta": sum(1 for l in linhas if l["cls"] == "falta"), "falta_prox": sum(1 for l in linhas if l["cls"] == "atencao" and l["falta"]),
            "sem_contagem": sum(1 for l in linhas if l["cls"] == "neutro"), "rev": rev}


def rotulo(a) -> str:
    """Nome com medidas e material, para listas de escolha."""
    return " · ".join(x for x in (a.nome, a.dim, a.mat) if x) + f" ({a.un})"


def fmt(v: float) -> str:
    v = round(v, 2)
    return (f"{v:,.0f}" if v == int(v) else f"{v:,.2f}").replace(",", "X").replace(".", ",").replace("X", ".")


# ---------------------------------------------------------------- baixa
def pecas_do_dia(db: Session, dia: date) -> list[dict]:
    """Peças programadas para o dia (programação vigente), ainda não fabricadas, para a baixa por peça."""
    from . import programacao as pg
    rev = pg.revisao_atual(db)
    if not rev:
        return []
    its = list(db.scalars(select(ItemProg).where(ItemProg.revisao_id == rev.id, ItemProg.data == dia).order_by(ItemProg.nave, ItemProg.forma)))
    cods = [i.codigo for i in its if i.codigo]
    pecas = {p.codigo: p for p in db.scalars(select(Peca).where(Peca.codigo.in_(cods or [""])))}
    ja = {c for (c,) in db.execute(select(MovAcessorio.codigo).where(MovAcessorio.tipo == "baixa", MovAcessorio.codigo.in_(cods or [""])).distinct())}
    out = []
    for i in its:
        p = pecas.get(i.codigo or "")
        if not p:
            continue
        out.append({"codigo": p.codigo, "peca": p.peca, "obra": p.obra.nome if p.obra else (i.obra or ""), "nave": i.nave, "forma": i.forma,
                    "qtd": i.qtd or 1, "fabricada": p.fabricada, "baixada": p.codigo in ja})
    return out


def baixar(db: Session, quem: str, linhas: list[dict], obra: str = "", peca: str = "", codigo: str = "", nave: str = "", obs: str = "") -> int:
    """linhas: [{acessorio_id, qtd, projeto}]. Grava as baixas num mesmo lote. Devolve quantas gravou."""
    lote = uuid.uuid4().hex[:12]
    n = 0
    agora = datetime.now()
    for l in linhas:
        if not l.get("qtd") or l["qtd"] <= 0:
            continue
        db.add(MovAcessorio(acessorio_id=l["acessorio_id"], tipo="baixa", qtd=float(l["qtd"]), projeto=l.get("projeto"), quando=agora,
                            quem=quem[:60], obra=obra[:120], peca=peca[:60], codigo=codigo[:30], nave=nave[:10], obs=obs[:300], lote=lote))
        n += 1
    db.commit()
    return n


# ---------------------------------------------------------------- neoprene: placas a pedir
NEOPRENE = "Neoprene / elastômero"


def _medidas(dim: str) -> tuple[float, float, float] | None:
    """(espessura, a, b) em mm a partir de '360 x 360 x 10' ou '20 x 300 x 330': a espessura é a menor medida."""
    ns = [float(x.replace(",", ".")) for x in re.findall(r"\d+(?:[.,]\d+)?", dim or "")]
    if len(ns) != 3 or min(ns) <= 0:
        return None
    ns.sort()
    return ns[0], ns[1], ns[2]


def _placas(rets: list[tuple[float, float]], lado: float = 1000, folga: float = 5) -> int:
    """Quantas placas lado x lado cabem os retângulos (com folga de corte entre peças, girando quando ajuda)."""
    if not rets:
        return 0
    rets = [(a, b) for a, b in rets if a <= lado and b <= lado]
    try:
        from rectpack import MaxRectsBssf, SORT_AREA, newPacker
        pk = newPacker(pack_algo=MaxRectsBssf, sort_algo=SORT_AREA, rotation=True)
        for a, b in rets:
            pk.add_rect(a + folga, b + folga)
        pk.add_bin(lado + folga, lado + folga, count=float("inf"))
        pk.pack()
        return len(pk)
    except ImportError:      # sem a biblioteca: área com 15% de perda
        import math
        return math.ceil(sum(a * b for a, b in rets) / (lado * lado) / 0.85)


def neoprene(db: Session, hoje: date) -> dict:
    """Neoprene/elastômero das peças a expedir (fabricadas, ainda não expedidas, obras ativas) e das planejadas (plano
    oficial, ainda não fabricadas, inclui atrasadas de até 2 semanas), agrupado por espessura e encaixado em placas de 1 m²."""
    from . import programacao as pg
    obras = {o.id: o for o in db.scalars(select(Obra).where(Obra.ativa.is_(True)))}
    expedir = list(db.scalars(select(Peca).where(Peca.obra_id.in_(list(obras) or [0]), Peca.fabricada.is_(True),
                                                 Peca.data_expedida.is_(None), Peca.montada.is_not(True))))
    rev = pg.revisao_atual(db)
    plan: list[tuple[Peca, int]] = []
    if rev:
        its = list(db.scalars(select(ItemProg).where(ItemProg.revisao_id == rev.id, ItemProg.data >= hoje - timedelta(days=14))
                              .order_by(ItemProg.data)))
        cods = list({i.codigo for i in its if i.codigo})
        pecas = {p.codigo: p for p in db.scalars(select(Peca).where(Peca.codigo.in_(cods or [""])))}
        vistos: set = set()
        for i in its:
            p = pecas.get(i.codigo or "")
            if not p or p.fabricada or p.codigo in vistos:
                continue
            vistos.add(p.codigo)
            plan.append((p, 1))
    todos = [p.codigo for p in expedir] + [p.codigo for p, _ in plan]
    comps = {c.codigo: c for c in db.scalars(select(ComplementoPeca).where(ComplementoPeca.codigo.in_(todos or [""])))}
    fichas = {f.codigo: f for f in db.scalars(select(FichaFab))}
    idx = cad.indice(db)
    itens: dict[str, dict] = {}
    pecas_com = {"expedir": set(), "planejado": set()}
    for orig, lista in (("expedir", [(p, 1) for p in expedir]), ("planejado", plan)):
        for p, n in lista:
            f = fichas.get(p.codigo)
            for it in itens_da_peca(db, p, cad.de_peca(idx, p), dict(f.dados) if f else {}, comps.get(p.codigo), tipo_f=fichas.get(fch.chave_tipo(p))):
                if it["familia"] != NEOPRENE:
                    continue
                x = itens.setdefault(it["chave"], {"nome": it["nome"], "un": it["un"], "dim": it["dim"], "mat": it["mat"],
                                                   "expedir": 0.0, "planejado": 0.0, "obras": defaultdict(float)})
                x[orig] += it["qtd"] * n
                x["obras"][p.obra.nome if p.obra else ""] += it["qtd"] * n
                pecas_com[orig].add(p.codigo)
    grupos: dict[tuple, dict] = {}
    sem_medida = []
    for x in sorted(itens.values(), key=lambda x: (-(x["expedir"] + x["planejado"]), x["nome"])):
        x["total"] = x["expedir"] + x["planejado"]
        x["obras"] = dict(x["obras"])
        m = _medidas(x["dim"])
        if not m or (x["un"] or "un").lower() not in ("un", "und", "pç", "pc", "peça"):
            sem_medida.append(x)
            continue
        esp, a, b = m
        mt = _limpo(x["mat"])
        cl = mt.title() if "SHORE" in mt else "Elastômero"      # neoprene com dureza própria não sai da mesma placa
        g = grupos.setdefault((esp, cl), {"esp": esp, "mat": cl, "itens": [], "rets": [], "rets_plan": [], "pecas": 0, "area": 0.0})
        x["area_un"] = a * b / 1e6
        g["itens"].append(x)
        q = int(round(x["total"]))
        g["rets"] += [(a, b)] * q
        g["rets_plan"] += [(a, b)] * int(round(x["planejado"]))
        g["pecas"] += q
        g["area"] += x["area_un"] * q
    for g in grupos.values():
        g["placas"] = _placas(g.pop("rets"))
        g["placas_plan"] = _placas(g.pop("rets_plan"))
    return {"grupos": [grupos[k] for k in sorted(grupos)], "sem_medida": sem_medida,
            "n_expedir": len(pecas_com["expedir"]), "n_planejado": len(pecas_com["planejado"]),
            "plano": rev.nome if rev else "", "pecas_expedir": len(expedir), "pecas_plano": len(plan)}
