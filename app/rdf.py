"""RDF: relatório diário de fabricação.

A fábrica continua bipando as etapas e preenchendo as fichas no Plannix; o app lê (etapas.sql), calcula o PPC de cada
processo e sugere a causa do que não saiu. Quem confirma causas, lança ocorrências e fecha o dia é a Produção ou o PCP.

Regras (combinadas no esboço):
1. Programa de referência = revisão publicada até o início do turno do dia (replanejar no próprio dia não melhora o PPC).
2. Dia de produção = turno: começa às TURNO h e vai até TURNO h do dia seguinte.
3. Peça idêntica concretada no lugar da programada segue a regra do programado x realizado (substitutas).
4. Peça fora do programa soma volume, nunca PPC.
5. Cadeia de prazos por etapa em relação ao dia da concretagem (CADEIA).
6. Dia fechado vira retrato; o que mudar depois aparece como ajuste.
"""
from __future__ import annotations

import io
import json
import re
from collections import Counter, defaultdict
from datetime import date, datetime, time, timedelta

import pandas as pd
from sqlalchemy import delete, insert, select
from sqlalchemy.orm import Session

from . import programacao as pg
from .models import (AcoPeca, Apontamento, Armacao, Config, Divulgacao, EtapaBip, ItemProg, MovAcessorio, Obra, Peca,
                     RDFDia, Rejeicao, RevisaoProg)
from .plannix import BAHIA

TURNO = 6
NAVES = ["N1", "N2", "N3"]
ARM = "ARM"
NOMES_AREA = {"N1": "Nave 1", "N2": "Nave 2", "N3": "Nave 3", "": "Todas as naves", ARM: "Nave 4 · Armação"}
# etapa: (nome, prazo em dias em relação à concretagem)
CADEIA = [("CORTEDOBRA", "Corte e dobra", -2), ("ARMACAO", "Armação", -1), ("FORMA", "Fôrma pronta", 0),
          ("CONCRETAGEM", "Concretagem", 0), ("ACABAMENTO", "Acabamento", 1), ("QUALIDADE", "Liberação qualidade", 2)]
CURTO = {"CORTEDOBRA": "Corte", "ARMACAO": "Arm.", "FORMA": "Fôrma", "CONCRETAGEM": "Conc.", "ACABAMENTO": "Acab.", "QUALIDADE": "Lib."}
NOME_ETAPA = {"CORTEDOBRA": "Corte e dobra", "ARMACAO": "Armação", "FORMA": "Fôrma", "FORMAARMACAO": "Fôrma e armação",
              "CONCRETAGEM": "Concretagem", "ACABAMENTO": "Acabamento", "QUALIDADE": "Liberação qualidade"}
CAUSAS_ARM = ["Material · falta de bitola", "Corte e dobra atrasado", "Mão de obra", "Projeto / liberação", "Prioridade mudou",
              "Equipamento", "Apontamento no Plannix", "Outros"]
NAO_FEITO = ("NÃO REALIZADA", "COM ATRASO")


# ---------------------------------------------------------------- tempo
def agora() -> datetime:
    return datetime.now(BAHIA).replace(tzinfo=None)


def dia_prod(dt: datetime | None) -> date | None:
    """Dia de produção de um horário local da fábrica (bip das 03h conta para o dia anterior)."""
    return (dt - timedelta(hours=TURNO)).date() if dt else None


def hoje_prod() -> date:
    return dia_prod(agora())


def local(dt: datetime | None) -> datetime | None:
    """Horário gravado pelo servidor (naive, fuso do servidor) no horário da fábrica."""
    return dt.astimezone(BAHIA).replace(tzinfo=None) if dt else None


def ultimo_dia(d: date | None = None) -> date:
    """Último dia de produção já encerrado (pula domingo)."""
    d = (d or hoje_prod()) - timedelta(days=1)
    return d - timedelta(days=1) if d.weekday() == 6 else d


def f_d(d) -> str:
    return d.strftime("%d/%m") if d else ""


def f_dh(dt) -> str:
    return dt.strftime("%d/%m %H:%M") if dt else ""


DIAS = ["segunda", "terça", "quarta", "quinta", "sexta", "sábado", "domingo"]


def nome_dia(d: date) -> str:
    return f"{DIAS[d.weekday()].capitalize()}, {d:%d/%m/%Y}"


# ---------------------------------------------------------------- leitura dos bips (etapas.sql)
def _dt(v) -> datetime | None:
    v = str(v or "").strip()
    if not v or v.startswith("1900"):
        return None
    for fmt, n in (("%Y-%m-%d %H:%M", 16), ("%Y-%m-%d", 10)):
        try:
            return datetime.strptime(v[:n], fmt)
        except ValueError:
            continue
    return None


def _num(v) -> float | None:
    v = str(v or "").strip().replace(",", ".")
    try:
        return float(v) if v else None
    except ValueError:
        return None


def _horas(v) -> float | None:
    """QTDEHORA é texto no Plannix: aceita '1,5', '1.5' e '01:30' (h:min)."""
    t = str(v or "").strip()
    if ":" in t:
        try:
            h, m = (t.split(":") + ["0"])[:2]
            return int(h) + int(m) / 60
        except ValueError:
            return None
    return _num(t)


def _sim(v) -> bool:
    return str(v or "").strip().upper() in ("1", "S", "SIM", "TRUE", "T", "Y")


def importar_etapas(db: Session, conteudo: bytes) -> dict:
    df = pd.read_csv(io.StringIO(conteudo.decode("latin-1")), sep="\t", dtype=str, keep_default_na=False, quoting=3)
    if "Tipo" not in df.columns or "Etapa" not in df.columns:
        raise ValueError("Arquivo de etapas sem as colunas Tipo e Etapa.")
    linhas, equipes = [], {}
    cont, verif = Counter(), defaultdict(Counter)
    for r in df.to_dict("records"):
        tipo = str(r.get("Tipo", "")).strip().upper()
        if tipo == "EQUIPE":
            cod = str(r.get("Código", "")).strip()
            if cod:
                equipes[cod] = {"nome": str(r.get("Etapa", "")).strip(), "tipo": str(r.get("Equipe", "")).strip(),
                                "resp": str(r.get("Fôrma", "")).strip()}
            continue
        cod = str(r.get("Código", "")).strip()
        et = str(r.get("Etapa", "")).strip().upper()
        if not re.fullmatch(r"\d+", cod) or et not in NOME_ETAPA:
            continue
        v, dv = "", None
        if _sim(r.get("Recusado")):
            v, dv = "R", _dt(r.get("Data recusado"))
        elif _sim(r.get("Liberado")):
            v, dv = "L", _dt(r.get("Data liberado"))
        elif _sim(r.get("Pendente")):
            v = "P"
        elif _sim(r.get("Aguardando")):
            v = "A"
        linhas.append({"codigo": cod, "etapa": et, "quando": _dt(r.get("Data")), "registro": _dt(r.get("Registro")),
                       "equipe": str(r.get("Equipe", "")).strip()[:20], "homens": _num(r.get("Homens")),
                       "horas": _horas(r.get("Horas")), "valor": _num(r.get("Valor")),
                       "forma": str(r.get("Fôrma", "")).strip()[:30], "mobile": _sim(r.get("Mobile")),
                       "verif": v, "data_verif": dv})
        cont[et] += 1
        verif[et][v or "-"] += 1
    db.execute(delete(EtapaBip))
    for i in range(0, len(linhas), 5000):
        db.execute(insert(EtapaBip), linhas[i:i + 5000])
    _grava(db, "equipes_plannix", json.dumps(equipes, ensure_ascii=False))
    resumo = {"bips": len(linhas), "pecas": len({l["codigo"] for l in linhas}), "equipes": len(equipes),
              "por_etapa": dict(cont), "verif": {k: dict(v) for k, v in verif.items()},
              "com_equipe": sum(1 for l in linhas if l["equipe"] not in ("", "0")),
              "com_hh": sum(1 for l in linhas if l["homens"] and l["horas"])}
    db.commit()
    return resumo


def _cfg(db: Session, k: str, padrao: str = "") -> str:
    c = db.get(Config, k)
    return c.valor if c and c.valor is not None else padrao


def _grava(db: Session, k: str, v: str) -> None:
    c = db.get(Config, k)
    if c:
        c.valor = v
    else:
        db.add(Config(chave=k, valor=v))


def equipes(db: Session) -> dict:
    try:
        return json.loads(_cfg(db, "equipes_plannix") or "{}")
    except ValueError:
        return {}


def nome_equipe(eqs: dict, cod: str) -> str:
    if not cod or cod == "0":
        return ""
    e = eqs.get(cod) or {}
    return e.get("nome") or f"equipe {cod}"


def etapas_lidas(db: Session) -> set[str]:
    """Etapas que já chegaram do Plannix (sem elas, a coluna fica 'sem dado' em vez de 'sem bip')."""
    out = {e for (e,) in db.execute(select(EtapaBip.etapa).distinct())}
    if db.scalar(select(EtapaBip.id).where(EtapaBip.etapa == "ACABAMENTO", EtapaBip.verif == "L").limit(1)):
        out.add("QUALIDADE")
    return out


def bips(db: Session, codigos) -> dict[str, dict[str, list[EtapaBip]]]:
    out: dict[str, dict[str, list]] = defaultdict(lambda: defaultdict(list))
    cods = sorted({c for c in codigos if c})
    for i in range(0, len(cods), 1000):
        for b in db.scalars(select(EtapaBip).where(EtapaBip.codigo.in_(cods[i:i + 1000])).order_by(EtapaBip.quando)):
            out[b.codigo][b.etapa].append(b)
    return out


# ---------------------------------------------------------------- programa de referência
def revisao_referencia(db: Session, d: date) -> RevisaoProg | None:
    """A revisão vigente no início do turno do dia (publicada até lá); sem nenhuma, a mais recente que cobre o dia."""
    corte = datetime.combine(d, time(TURNO), tzinfo=BAHIA).astimezone().replace(tzinfo=None)
    q = (select(RevisaoProg).where(RevisaoProg.rascunho.is_not(True), RevisaoProg.inicio <= d, RevisaoProg.fim >= d)
         .order_by(RevisaoProg.criada_em.desc(), RevisaoProg.id.desc()))
    return db.scalar(q.where(RevisaoProg.criada_em <= corte)) or db.scalar(q)


def revisao_vigente(db: Session, d: date) -> RevisaoProg | None:
    from .pxr_rel import revisao_para
    return revisao_para(db, d)


def _chave_item(i: ItemProg) -> tuple:
    return (i.data, i.codigo) if i.codigo else (i.data, i.peca, i.obra, i.forma)


def itens_espelho(db: Session, ref: RevisaoProg, vig: RevisaoProg | None, d: date) -> dict[int, ItemProg]:
    """Para cada item do dia na revisão de referência, o item igual (mesmo dia e código) na revisão vigente: a causa
    lançada aqui vale também no programado x realizado."""
    if not vig or vig.id == ref.id:
        return {}
    vs = {_chave_item(i): i for i in db.scalars(select(ItemProg).where(ItemProg.revisao_id == vig.id, ItemProg.data == d))}
    return {i.id: vs[_chave_item(i)] for i in db.scalars(select(ItemProg).where(ItemProg.revisao_id == ref.id, ItemProg.data == d))
            if _chave_item(i) in vs}


# ---------------------------------------------------------------- nave da peça
def nave_da_forma(nome: str) -> str:
    m = re.search(r"\bN(?:AVE)?\s*0?([123])\b", (nome or "").upper())
    return f"N{m[1]}" if m else ""


def naves_programadas(db: Session, rev: RevisaoProg | None, codigos) -> dict[str, str]:
    """Nave em que a revisão programou cada código (a última data)."""
    if not rev:
        return {}
    out, cods = {}, sorted({c for c in codigos if c})
    for i in range(0, len(cods), 1000):
        for c, nv, _ in db.execute(select(ItemProg.codigo, ItemProg.nave, ItemProg.data).where(
                ItemProg.revisao_id == rev.id, ItemProg.codigo.in_(cods[i:i + 1000])).order_by(ItemProg.data)):
            if nv:
                out[c] = nv
    return out


def primeira_programacao(db: Session, rev: RevisaoProg | None, codigos) -> dict[str, date]:
    if not rev:
        return {}
    out, cods = {}, sorted({c for c in codigos if c})
    for i in range(0, len(cods), 1000):
        for c, d in db.execute(select(ItemProg.codigo, ItemProg.data).where(
                ItemProg.revisao_id == rev.id, ItemProg.codigo.in_(cods[i:i + 1000]))):
            out[c] = min(d, out.get(c, d))
    return out


# ---------------------------------------------------------------- cadeia de etapas de uma peça
def _primeiro(bs: list[EtapaBip]) -> EtapaBip | None:
    bs = [b for b in bs if b.quando]
    return min(bs, key=lambda b: b.quando) if bs else None


def cadeia_peca(p: Peca | None, d: date, bp: dict, lidas: set, armada_app: datetime | None, hoje: date, eqs: dict) -> dict:
    """Situação de cada etapa da peça programada para concretar em d.
    st: ok (no prazo) | atraso (fez depois do prazo) | falta (prazo passou sem bip) | aguarda (prazo ainda não chegou)
        | sd (etapa ainda não lida do Plannix) | conf (feita, data a confirmar)."""
    out = {}
    for et, nome, off in CADEIA:
        prazo = d + timedelta(days=off)
        quando, eq, fonte, extra = None, "", "", ""
        tem = et in lidas
        if et == "CONCRETAGEM":
            tem = True
            if p and p.data_fabricacao:
                quando = datetime.combine(p.data_fabricacao, time(12))
                b = _primeiro(bp.get("CONCRETAGEM", []))
                eq = nome_equipe(eqs, b.equipe) if b else ""
            elif p and p.fabricada:
                out[et] = {"st": "conf", "quando": "", "dia": "", "equipe": "", "fonte": "Plannix", "prazo": f_d(prazo)}
                continue
        elif et == "QUALIDADE":
            libs = [b for b in bp.get("ACABAMENTO", []) if b.verif == "L"]
            if libs:
                b = min(libs, key=lambda b: (b.data_verif or b.quando or datetime.max))
                quando = b.data_verif or b.quando
            elif any(b.verif == "R" for b in bp.get("ACABAMENTO", [])):
                extra = "recusado"
        elif et == "FORMA":
            cand = [x for x in (_primeiro(bp.get("FORMA", [])), _primeiro(bp.get("FORMAARMACAO", []))) if x]
            tem = tem or "FORMAARMACAO" in lidas
            if cand:
                b = max(cand, key=lambda b: b.quando)
                quando, eq = b.quando, nome_equipe(eqs, b.equipe)
        else:
            b = _primeiro(bp.get(et, []))
            if b:
                quando, eq = b.quando, nome_equipe(eqs, b.equipe)
            elif not tem and p and et in ("CORTEDOBRA", "ARMACAO"):   # bips ainda não lidos: hora do "all data" do Plannix
                h = p.hora_armacao if et == "ARMACAO" else p.hora_corte_dobra
                if h:
                    quando, fonte = h, "Plannix (última hora)"
                if et == "ARMACAO" and not quando and armada_app:
                    quando, fonte = armada_app, "marcada no app"
                tem = True
            elif et == "ARMACAO" and armada_app and not b:
                quando, fonte = armada_app, "marcada no app"
        if p is None:
            out[et] = {"st": "na", "quando": "", "dia": "", "equipe": "", "fonte": "", "prazo": f_d(prazo)}
            continue
        if et == "CONCRETAGEM":
            qd = p.data_fabricacao
        else:
            qd = dia_prod(quando) if et != "QUALIDADE" else (quando.date() if quando else None)
        if qd:
            st = "ok" if qd <= prazo else "atraso"
        elif not tem:
            st = "sd"
        else:
            st = "falta" if prazo < hoje else "aguarda"
        out[et] = {"st": st, "quando": f_dh(quando) if et != "CONCRETAGEM" else f_d(qd), "dia": f_d(qd), "equipe": eq,
                   "fonte": fonte, "prazo": f_d(prazo), "extra": extra}
    return out


# ---------------------------------------------------------------- causa sugerida
def liberacao(p: Peca | None, desenho, cad: dict, rej: list[Rejeicao], acab: list | None = None) -> dict:
    """Se a peça está liberada: o projeto (desenho no Autodoc) para fabricar e, depois de concretada, a qualidade."""
    from .qualidade import valida
    if desenho is None:
        proj, proj_st = "sem desenho no Autodoc", "sd"
    elif desenho.bloqueado:
        proj, proj_st = f"projeto não liberado ({desenho.status or 'bloqueado'})", "nao"
    else:
        proj, proj_st = f"projeto liberado{' (rev ' + str(desenho.revisao) + ')' if desenho.revisao else ''}", "ok"
    qual, qual_st = "", ""
    if p and (p.fabricada or p.data_fabricacao):
        abertas = [r for r in rej if valida(r) and r.origem != "RECUSA" and not r.liberada]
        acab = [b for b in (acab or []) if b.quando]
        ult = max(acab, key=lambda b: (b.data_verif or b.quando)) if acab else None
        libs = [b for b in acab if b.verif == "L"]
        if abertas:
            qual, qual_st = f"rejeição em aberto ({abertas[-1].etapa or 'inspeção'})", "nao"
        elif libs:
            dl = min((b.data_verif or b.quando) for b in libs)
            qual, qual_st = f"liberada pela qualidade {dl:%d/%m}", "ok"
        elif ult and ult.verif == "R":
            qual, qual_st = "acabamento recusado pela qualidade", "nao"
        elif ult and ult.verif == "P":
            qual, qual_st = "pendente na qualidade", "agu"
        elif ult:
            qual, qual_st = "aguardando verificação da qualidade", "agu"
        elif acab is not None and "ACABAMENTO" in (cad.get("_lidas") or ()):
            qual, qual_st = "acabamento sem bip (não liberada)", "agu"
        else:
            qual, qual_st = "aguardando liberação da qualidade", "agu"
    return {"proj": proj, "proj_st": proj_st, "qual": qual, "qual_st": qual_st}


def sugerir(l, cad: dict, rej: list[Rejeicao], forma_ocupada: str, lib: dict | None = None) -> tuple[str, str]:
    """Causa provável de a peça não ter concretado, pela primeira etapa que falhou. ('', '') = sem sugestão."""
    d = l.item.data
    from .qualidade import valida
    abertas = [r for r in rej if valida(r) and r.origem != "RECUSA" and not r.liberada and r.data and r.data.date() <= d]
    if abertas:
        r = abertas[-1]
        return "Qualidade / retrabalho", f"rejeição em aberto desde {r.data:%d/%m}: {r.etapa or 'inspeção'}"
    if lib and lib.get("proj_st") == "nao":
        return "Projeto / liberação", lib["proj"]
    arm, cor = cad.get("ARMACAO") or {}, cad.get("CORTEDOBRA") or {}
    if arm.get("st") == "falta":
        return "Armação", f"sem bip de armação até {f_d(d)} {TURNO:02d}h" + (" (corte e dobra também sem bip)" if cor.get("st") == "falta" else "")
    if forma_ocupada:
        return "Fôrma", forma_ocupada
    c = cad.get("FORMA") or {}
    if c.get("st") == "falta":
        return "Fôrma", f"sem bip de fôrma pronta em {f_d(d)}"
    if arm.get("st") == "atraso" and arm.get("dia") and arm["dia"] and arm.get("quando"):
        return "Armação", f"armação bipada só em {arm['quando']} (prazo {arm['prazo']})"
    return "", ""


def _formas_ocupadas(d: date, antes: list) -> dict[str, str]:
    """Fôrma (nome na programação) -> por que estava ocupada no dia, pelas linhas do programa de referência dos 30 dias
    anteriores (com a regra das peças idênticas): peça atrasada concretada nela no dia, ou fila da fôrma atrasada
    (peça programada antes nela que ainda não tinha saído)."""
    out = {}
    for l in sorted(antes, key=lambda l: l.item.data):
        i = l.item
        if not i.forma or i.data >= d:
            continue
        if l.data_fab == d:
            out[i.forma] = f"fôrma ocupada pela {i.peca}, programada para {f_d(i.data)} e concretada hoje"
        elif l.status in ("NÃO REALIZADA", "PENDENTE") or (l.data_fab and l.data_fab > d):
            out.setdefault(i.forma, f"fila da fôrma atrasada: {i.peca} (programada para {f_d(i.data)}) ainda não tinha saído")
    return out


# ---------------------------------------------------------------- RDF de produção (nave e dia)
def _vol(l) -> float:
    i = l.item
    if not i.volume:
        return 0.0
    return i.volume * (l.qtd / i.qtd) if i.qtd else i.volume


def linhas_periodo(db: Session, ini: date, fim: date, margem: int = 30) -> dict[date, tuple]:
    """Programado x realizado de cada dia contra o seu programa de referência: {dia: (ref, linhas do dia, linhas dos 30
    dias anteriores)}. Dias com a mesma revisão de referência são calculados juntos (as substitutas são da revisão
    inteira)."""
    hoje = hoje_prod()
    refs: dict[int, list[date]] = defaultdict(list)
    rv: dict[int, RevisaoProg] = {}
    d = ini
    while d <= fim:
        ref = revisao_referencia(db, d)
        if ref:
            refs[ref.id].append(d)
            rv[ref.id] = ref
        d += timedelta(days=1)
    out = {}
    for rid, ds in refs.items():
        por = defaultdict(list)
        for l in pg.linhas(db, rv[rid], min(ds) - timedelta(days=margem), max(ds), hoje=hoje):
            por[l.item.data].append(l)
        for d in ds:
            out[d] = (rv[rid], por.get(d, []), [l for k in range(1, margem + 1) for l in por.get(d - timedelta(days=k), [])])
    return out


def producao(db: Session, d: date, nave: str = "", pre: tuple | None = None) -> dict:
    """Tudo o que o RDF de produção mostra para a nave ('' = todas) no dia. Só tipos simples: vira o retrato do dia.
    pre = (revisão de referência, linhas do dia, linhas dos 30 dias anteriores) já calculados por linhas_periodo."""
    hoje = hoje_prod()
    ref = pre[0] if pre else revisao_referencia(db, d)
    vig = revisao_vigente(db, d)
    r = {"dia": d.isoformat(), "dia_txt": nome_dia(d), "nave": nave, "nave_txt": NOMES_AREA.get(nave, nave),
         "em_andamento": d >= hoje, "linhas": [], "fora": [], "gerado": f_dh(agora())}
    lidas = etapas_lidas(db)
    r["lidas"] = sorted(lidas)
    if pre:
        todas, antes = pre[1], pre[2]
    elif ref:
        ls_ = pg.linhas(db, ref, d - timedelta(days=30), d, hoje=hoje)
        todas, antes = [l for l in ls_ if l.item.data == d], [l for l in ls_ if l.item.data < d]
    else:
        todas, antes = [], []
    if ref:
        r["ref"] = {"id": ref.id, "nome": ref.nome, "publicada": f_dh(local(ref.criada_em)),
                    "mudou": bool(vig and vig.id != ref.id), "vig": vig.nome if vig and vig.id != ref.id else ""}
    ls = [l for l in todas if not nave or l.item.nave == nave]
    cods_dia = {l.item.codigo for l in todas if l.item.codigo} | {l.troca for l in todas if l.troca}
    bp = bips(db, {l.item.codigo for l in ls} | {l.troca for l in ls if l.troca})
    eqs = equipes(db)
    arm_app = {a.codigo: local(a.armado_em) for a in db.scalars(select(Armacao).where(Armacao.codigo.in_({l.item.codigo for l in ls if l.item.codigo})))}
    rej: dict[str, list] = defaultdict(list)
    for x in db.scalars(select(Rejeicao).where(Rejeicao.codigo.in_({l.item.codigo for l in ls if l.item.codigo} | {l.troca for l in ls if l.troca})).order_by(Rejeicao.data)):
        rej[x.codigo].append(x)
    esp = itens_espelho(db, ref, vig, d) if ref else {}
    ocup = _formas_ocupadas(d, antes)

    from . import autodoc
    ad_idx = autodoc.indice(db)
    obra_id = {o.nome: o.id for o in db.scalars(select(Obra))}
    trocas = {l.troca for l in ls if l.troca}
    pecas_troca = {p.codigo: p for p in db.scalars(select(Peca).where(Peca.codigo.in_(trocas)))} if trocas else {}
    # linhas do programa (uma por item; peças iguais na mesma fôrma ficam juntas na tela)
    for l in ls:
        i, p = l.item, l.peca
        cad = cadeia_peca(p, d, bp.get(i.codigo, {}), lidas, arm_app.get(i.codigo), hoje, eqs) if i.codigo else {}
        feito = l.status == "NO PRAZO" or (l.status == "DATA A CONFIRMAR")
        if l.status == "NO PRAZO":
            sit = "concretou" if not l.data_fab or l.data_fab == d else f"adiantada ({f_d(l.data_fab)})"
        elif l.status == "COM ATRASO":
            sit = f"concretou {f_d(l.data_fab)}"
        elif l.status == "DATA A CONFIRMAR":
            sit = "feita, data a confirmar"
        elif l.status == "PENDENTE":
            sit = "aguardando"
        else:
            sit = "não concretou"
        ap = l.ap if (l.ap and l.ap.causa) else (esp[i.id].apontamento if i.id in esp and esp[i.id].apontamento else l.ap)
        # peça idêntica concretada no lugar: a liberação é a da que foi feita
        cod_lib = l.troca or i.codigo
        p_lib = pecas_troca.get(l.troca) if l.troca else p
        lib = liberacao(p_lib, autodoc.de(ad_idx, p.obra_id if p else obra_id.get(i.obra), i.peca), {**cad, "_lidas": lidas},
                        rej.get(cod_lib, []), bp.get(cod_lib, {}).get("ACABAMENTO", []) if cod_lib else None)
        sug_c, sug_d = ("", "")
        if not feito and l.status != "PENDENTE":
            sug_c, sug_d = sugerir(l, cad, rej.get(i.codigo, []), ocup.get(i.forma, ""), lib)
        cad_bip = cad.get("CONCRETAGEM", {})
        r["linhas"].append({
            "item_id": i.id, "codigo": i.codigo or "", "peca": i.peca, "obra": i.obra, "produto": i.produto, "forma": i.forma,
            "nave": i.nave, "qtd": l.qtd, "m3": round(_vol(l), 3), "status": l.status, "situacao": sit, "feito": feito,
            "troca": l.troca or "", "cadeia": cad, "equipe": cad_bip.get("equipe", ""),
            "causa": (ap.causa if ap else "") or "", "detalhe": (ap.comentario if ap else "") or "",
            "acao": (ap.acao if ap else "") or "", "resp": (ap.responsavel if ap else "") or "",
            "sug_causa": sug_c, "sug_detalhe": sug_d,
            "lib": lib, "rej": [{"etapa": x.etapa, "data": f_d(x.data), "liberada": x.liberada} for x in rej.get(i.codigo, [])]})

    # fora do programa: concretadas no dia nesta nave e que não estavam no programa do dia
    feitas_dia = list(db.scalars(select(Peca).where(Peca.data_fabricacao == d)))
    fora_p = [p for p in feitas_dia if p.codigo not in cods_dia]
    nv_prog = naves_programadas(db, vig or ref, {p.codigo for p in fora_p})
    prim = primeira_programacao(db, vig or ref, {p.codigo for p in fora_p})
    obras = {o.id: o.nome for o in db.scalars(select(Obra))}
    bp_fora = bips(db, {p.codigo for p in fora_p})
    rej_fora: dict[str, list] = defaultdict(list)
    for x in db.scalars(select(Rejeicao).where(Rejeicao.codigo.in_({p.codigo for p in fora_p} or {""})).order_by(Rejeicao.data)):
        rej_fora[x.codigo].append(x)
    for p in sorted(fora_p, key=lambda p: (p.peca, p.codigo)):
        nv = nave_da_forma(p.forma_fab) or nv_prog.get(p.codigo, "")
        if nave and nv != nave:
            continue
        pd_ = prim.get(p.codigo)
        tipo = ("atrasada" if pd_ and pd_ < d else "adiantada" if pd_ and pd_ > d else "não programada")
        r["fora"].append({"codigo": p.codigo, "peca": p.peca, "obra": obras.get(p.obra_id, ""), "produto": p.produto,
                          "m3": round(p.volume or 0, 3), "tipo": tipo, "programada": f_d(pd_), "nave": nv or "?",
                          "forma": p.forma_fab,
                          "lib": liberacao(p, None, {"_lidas": lidas}, rej_fora.get(p.codigo, []), bp_fora.get(p.codigo, {}).get("ACABAMENTO", []))})

    # indicadores
    validas = [x for x in r["linhas"] if x["status"] not in ("SEM INFORMAÇÃO",)]
    prog = sum(x["qtd"] for x in validas)
    no_prazo = sum(x["qtd"] for x in validas if x["status"] == "NO PRAZO")
    pend = sum(x["qtd"] for x in validas if x["status"] == "PENDENTE")
    vprog = sum(x["m3"] for x in validas)
    vprazo = sum(x["m3"] for x in validas if x["status"] == "NO PRAZO")
    # volume concretado no dia nesta nave: programadas que saíram hoje + fora do programa
    v_hoje_prog = sum(x["m3"] for x in validas if x["status"] == "NO PRAZO" and x["situacao"] == "concretou")
    v_fora = sum(x["m3"] for x in r["fora"])
    r["kpi"] = {"prog": prog, "no_prazo": no_prazo, "pend": pend, "ppc": (no_prazo / prog) if prog and not pend else None,
                "vprog": round(vprog, 3), "vprazo": round(vprazo, 3), "ppc_vol": (vprazo / vprog) if vprog and not pend else None,
                "v_dia": round(v_hoje_prog + v_fora, 3), "v_fora": round(v_fora, 3),
                "nao": sum(1 for x in validas if not x["feito"] and x["status"] != "PENDENTE"),
                "sem_causa": sum(1 for x in validas if not x["feito"] and x["status"] != "PENDENTE" and not x["causa"])}
    # PPC de cada etapa da cadeia (só peças com código)
    r["etapas"] = []
    for et, nome, off in CADEIA:
        cs = [x["cadeia"].get(et) for x in r["linhas"] if x["cadeia"].get(et) and x["cadeia"][et]["st"] != "na"]
        c = Counter(x["st"] for x in cs)
        base = len(cs) - c["sd"]
        prazo = d + timedelta(days=off)
        r["etapas"].append({"etapa": et, "nome": nome, "off": off, "prazo": f_d(prazo), "n": len(cs), "ok": c["ok"] + c["conf"],
                            "atraso": c["atraso"], "falta": c["falta"], "aguarda": c["aguarda"], "sd": c["sd"] == len(cs) and bool(cs),
                            "ppc": (c["ok"] + c["conf"]) / base if base and not c["aguarda"] else None,
                            "andamento": bool(c["aguarda"])})
    # ocorrências, qualidade e material do dia
    r["ocorrencias"] = ocorrencias(db, d, nave)
    cods_nave = {x["codigo"] for x in r["linhas"] if x["codigo"]} | {x["codigo"] for x in r["fora"]}
    from .qualidade import valida
    r["rejeicoes_dia"] = [{"codigo": x.codigo, "peca": x.peca, "etapa": x.etapa, "item": x.item, "liberada": x.liberada}
                          for x in db.scalars(select(Rejeicao).where(Rejeicao.codigo.in_(cods_nave)))
                          if valida(x) and x.data and x.data.date() == d] if cods_nave else []
    r["material"] = material_do_dia(db, d, nave)
    return r


def ocorrencias(db: Session, d: date, nave: str) -> dict:
    areas = [nave] if nave else NAVES
    out = {}
    for a in areas:
        x = db.scalar(select(RDFDia).where(RDFDia.dia == d, RDFDia.area == a))
        out[a] = dict(x.ocorrencias or {}) if x else {}
    return out


def material_do_dia(db: Session, d: date, nave: str) -> list[dict]:
    ini = datetime.combine(d, time(TURNO), tzinfo=BAHIA).astimezone().replace(tzinfo=None)
    fim = ini + timedelta(days=1)
    q = select(MovAcessorio).where(MovAcessorio.tipo == "baixa", MovAcessorio.quando >= ini, MovAcessorio.quando < fim)
    if nave:
        q = q.where(MovAcessorio.nave == nave)
    from .models import Acessorio
    soma: dict[int, float] = defaultdict(float)
    for m in db.scalars(q):
        soma[m.acessorio_id] += m.qtd
    out = []
    for aid, q_ in soma.items():
        a = db.get(Acessorio, aid)
        if a:
            out.append({"nome": a.nome + (f" {a.dim}" if a.dim else ""), "qtd": q_, "un": a.un})
    return sorted(out, key=lambda x: x["nome"])


# ---------------------------------------------------------------- dias, fechamento e justificativas
def rdf_dia(db: Session, d: date, area: str, criar: bool = False) -> RDFDia | None:
    x = db.scalar(select(RDFDia).where(RDFDia.dia == d, RDFDia.area == area))
    if not x and criar:
        x = RDFDia(dia=d, area=area, ocorrencias={})
        db.add(x)
        db.flush()
    return x


CAMPOS_OCORR = {"parada_equip": 120, "parada_min": 6, "faltas": 120, "alugados": 160, "obs": 400}


def gravar_ocorrencias(db: Session, d: date, area: str, dados: dict, quem: str) -> RDFDia:
    x = rdf_dia(db, d, area, criar=True)
    if x.fechado_em:
        raise ValueError("Dia fechado: reabra para alterar.")
    oc = dict(x.ocorrencias or {})
    for k, lim in CAMPOS_OCORR.items():
        if k in dados:
            v = str(dados[k] or "").strip()[:lim]
            if k == "parada_min" and v:
                try:
                    v = str(int(float(v.replace(",", "."))))
                except ValueError:
                    raise ValueError("Minutos parados: informe um número.")
            oc[k] = v
    if "causas" in dados and isinstance(dados["causas"], dict):   # armação: causa por peça da lista
        cs = dict(oc.get("causas") or {})
        for k, v in dados["causas"].items():
            if isinstance(v, dict):
                cs[str(k)[:40]] = {"causa": str(v.get("causa") or "")[:60], "obs": str(v.get("obs") or "")[:200]}
        oc["causas"] = cs
    x.ocorrencias = oc
    x.atualizado_em, x.atualizado_por = datetime.now(), quem[:60]
    db.commit()
    return x


def justificar(db: Session, item_id: int, dados: dict) -> list[int]:
    """Grava causa, detalhe, ação e responsável no item da revisão de referência e no item igual da revisão vigente."""
    it = db.get(ItemProg, item_id)
    if not it:
        raise ValueError("Item da programação não encontrado.")
    x = db.scalar(select(RDFDia).where(RDFDia.dia == it.data, RDFDia.area == it.nave))
    if x and x.fechado_em:
        raise ValueError("Dia fechado: reabra para alterar a causa.")
    alvos = [it]
    vig = revisao_vigente(db, it.data)
    if vig and vig.id != it.revisao_id:
        m = itens_espelho(db, it.revisao, vig, it.data).get(it.id)
        if m:
            alvos.append(m)
    for t in alvos:
        ap = t.apontamento or Apontamento(item_id=t.id)
        for k, campo, lim in (("causa", "causa", 60), ("detalhe", "comentario", 500), ("acao", "acao", 300), ("resp", "responsavel", 80)):
            if k in dados:
                setattr(ap, campo, str(dados[k] or "").strip()[:lim])
        ap.atualizado_em = datetime.now()
        db.add(ap)
    db.commit()
    return [t.id for t in alvos]


def pendencias_fechamento(r: dict) -> list[str]:
    return [f'{x["peca"]} ({x["codigo"] or "lote"})' for x in r["linhas"]
            if not x["feito"] and x["status"] != "PENDENTE" and not x["causa"]]


def fechar(db: Session, d: date, area: str, quem: str, enviar: bool) -> RDFDia:
    if d >= hoje_prod():
        raise ValueError("O dia ainda está em andamento: só fecha depois do fim do turno.")
    r = producao(db, d, area)
    falta = pendencias_fechamento(r)
    if falta:
        raise ValueError("Falta a causa de: " + ", ".join(falta[:8]) + ("…" if len(falta) > 8 else ""))
    x = rdf_dia(db, d, area, criar=True)
    x.retrato = r
    x.fechado_em, x.fechado_por = datetime.now(), quem[:60]
    x.envio = {"pedido": agora().isoformat(timespec="minutes")} if enviar else None
    db.commit()
    return x


def reabrir(db: Session, d: date, area: str, quem: str) -> None:
    x = rdf_dia(db, d, area)
    if x:
        x.fechado_em, x.retrato, x.fechado_por = None, None, ""
        x.atualizado_em, x.atualizado_por = datetime.now(), quem[:60]
        db.commit()


def dias_abertos(db: Session, dias: int = 14) -> list[dict]:
    """Dias com programa nas naves, dos últimos 'dias', com a situação do fechamento e quantas peças não cumpridas
    ainda estão sem causa (causa da revisão de referência ou do item igual na vigente)."""
    fim = ultimo_dia()
    ini = fim - timedelta(days=dias)
    fechados = {(x.dia, x.area): x for x in db.scalars(select(RDFDia).where(RDFDia.dia >= ini, RDFDia.dia <= fim))}
    pre = linhas_periodo(db, ini, fim, margem=0)
    out = []
    for d in sorted(pre, reverse=True):
        ref, ls, _ = pre[d]
        vig = revisao_vigente(db, d)
        esp = itens_espelho(db, ref, vig, d) if vig and vig.id != ref.id else {}
        por: dict[str, dict] = defaultdict(lambda: {"nao": 0, "sem_causa": 0, "prog": 0})
        for l in ls:
            if l.item.nave not in NAVES or l.status == "SEM INFORMAÇÃO":
                continue
            c = por[l.item.nave]
            c["prog"] += l.qtd
            if l.status in NAO_FEITO:
                c["nao"] += l.qtd
                ap = l.ap if (l.ap and l.ap.causa) else (esp[l.item.id].apontamento if l.item.id in esp else None)
                if not (ap and ap.causa):
                    c["sem_causa"] += l.qtd
        if d.weekday() != 6:   # Nave 4 · Armação: a lista do dia (para concretar no próximo dia útil)
            ar = armacao(db, d, leve=True)
            if ar["linhas"]:
                x = fechados.get((d, ARM))
                nao = [l for l in ar["linhas"] if l["st"] in ("sem bip", "bip atrasado")]
                out.append({"dia": d.isoformat(), "dia_txt": f"{DIAS[d.weekday()][:3]} {d:%d/%m}", "nave": ARM,
                            "prog": sum(l["qtd"] for l in ar["linhas"]), "nao": len(nao), "sem_causa": sum(1 for l in nao if not l["causa"]),
                            "fechado": bool(x and x.fechado_em), "fechado_em": f_dh(local(x.fechado_em)) if x and x.fechado_em else "",
                            "fechado_por": x.fechado_por if x else "", "envio": (x.envio or {}) if x else {},
                            "ocorr": bool(x and any((x.ocorrencias or {}).get(k) for k in CAMPOS_OCORR))})
        for nv in sorted(por):
            x = fechados.get((d, nv))
            out.append({"dia": d.isoformat(), "dia_txt": f"{DIAS[d.weekday()][:3]} {d:%d/%m}", "nave": nv, **por[nv],
                        "fechado": bool(x and x.fechado_em), "fechado_em": f_dh(local(x.fechado_em)) if x and x.fechado_em else "",
                        "fechado_por": x.fechado_por if x else "", "envio": (x.envio or {}) if x else {},
                        "ocorr": bool(x and any((x.ocorrencias or {}).get(k) for k in CAMPOS_OCORR))})
    return out


def fechar_armacao(db: Session, d: date, quem: str, enviar: bool = False) -> RDFDia:
    if d >= hoje_prod():
        raise ValueError("O dia ainda está em andamento: só fecha depois do fim do turno.")
    a = armacao(db, d)
    falta = [x["peca"] for x in a["linhas"] if x["st"] in ("sem bip", "bip atrasado") and not x["causa"]]
    if falta:
        raise ValueError("Falta a causa de: " + ", ".join(falta[:8]) + ("…" if len(falta) > 8 else ""))
    x = rdf_dia(db, d, ARM, criar=True)
    x.retrato = a
    x.fechado_em, x.fechado_por = datetime.now(), quem[:60]
    x.envio = {"pedido": agora().isoformat(timespec="minutes")} if enviar else None
    db.commit()
    return x


# ---------------------------------------------------------------- RDF da armação
def _kg(p: Peca | None, qtd: int = 1) -> float | None:
    return round(p.peso_aco_frouxo * qtd, 2) if p and p.peso_aco_frouxo else None


def armacao(db: Session, d: date, leve: bool = False) -> dict:
    """Armação do dia d: a lista divulgada para concretar no próximo dia útil × bip de armação no Plannix."""
    from . import armacao as arm
    hoje = hoje_prod()
    alvo = arm.proximo_dia_util(d)
    dv = arm.ultima_divulgacao(db, alvo)
    if dv:
        itens, fonte = list(dv.itens or []), f"lista divulgada ao armador em {f_dh(local(dv.criada_em))}"
    else:
        ref = revisao_referencia(db, alvo)
        itens = [arm.foto(i) for i in arm.itens_do_dia(db, ref, alvo)] if ref else []
        fonte = "sem lista divulgada: programação vigente" if itens else "sem lista e sem programação"
    cods = {x["codigo"] for x in itens if x.get("codigo")}
    lidas = etapas_lidas(db)
    tem_bip = "ARMACAO" in lidas
    eqs = equipes(db)
    # bips de armação do dia (lista e fora dela)
    ini = datetime.combine(d, time(TURNO))
    fim = ini + timedelta(days=1)
    bips_dia = list(db.scalars(select(EtapaBip).where(EtapaBip.etapa == "ARMACAO", EtapaBip.quando >= ini, EtapaBip.quando < fim)))
    todos_cods = cods | {b.codigo for b in bips_dia}
    pecas = {p.codigo: p for p in db.scalars(select(Peca).where(Peca.codigo.in_(todos_cods)))} if todos_cods else {}
    bp = bips(db, cods)
    app = {a.codigo: a.armado_em for a in db.scalars(select(Armacao).where(Armacao.codigo.in_(cods)))} if cods else {}
    rd = rdf_dia(db, d, ARM)
    causas = ((rd.ocorrencias or {}).get("causas") or {}) if rd else {}
    linhas, sem_aco = [], []
    for x in itens:
        cod = x.get("codigo") or ""
        p = pecas.get(cod)
        qtd = int(x.get("qtd") or 1)
        if p and not p.peso_aco_frouxo:   # sem aço frouxo no Plannix (pista, protendida): não passa pela armação
            sem_aco.append(x.get("peca") or cod)
            continue
        b = _primeiro(bp.get(cod, {}).get("ARMACAO", [])) if cod else None
        quando, origem, eq = None, "", ""
        if b:
            quando, origem, eq = b.quando, "bip", nome_equipe(eqs, b.equipe)
        elif not tem_bip and p and p.hora_armacao:
            quando, origem = p.hora_armacao, "Plannix (última hora)"
        elif cod in app:
            quando, origem = local(app[cod]), "marcada no app"
        qd = dia_prod(quando)
        if qd and qd <= d:
            st = "no prazo"
        elif qd:
            st = "bip atrasado"
        elif p and p.fabricada and p.data_fabricacao and p.data_fabricacao <= alvo:
            st = "concretada sem bip"
        else:
            st = "aguardando" if d >= hoje else "sem bip"
        k = cod or f'{x.get("peca")}|{x.get("forma")}'
        linhas.append({"chave": k, "codigo": cod, "peca": x.get("peca"), "obra": x.get("obra"), "forma": x.get("forma"),
                       "nave": x.get("nave"), "qtd": qtd, "kg": _kg(p, qtd), "quando": f_dh(quando), "origem": origem,
                       "equipe": eq, "st": st, "causa": (causas.get(k) or {}).get("causa", ""),
                       "obs": (causas.get(k) or {}).get("obs", "")})
    adiantadas = []
    for b in bips_dia:
        if b.codigo in cods:
            continue
        p = pecas.get(b.codigo)
        adiantadas.append({"codigo": b.codigo, "peca": p.peca if p else "", "kg": _kg(p), "quando": f_dh(b.quando),
                           "equipe": nome_equipe(eqs, b.equipe)})
    kg_tot = sum(x["kg"] or 0 for x in linhas)
    kg_ok = sum(x["kg"] or 0 for x in linhas if x["st"] == "no prazo")
    n_ok = sum(x["qtd"] for x in linhas if x["st"] == "no prazo")
    n_tot = sum(x["qtd"] for x in linhas)
    aguarda = any(x["st"] == "aguardando" for x in linhas)
    # por equipe: tudo o que foi bipado no dia
    por_eq: dict[str, dict] = defaultdict(lambda: {"kg": 0.0, "pecas": 0, "hh": 0.0, "tipo": ""})
    for b in bips_dia:
        nm = nome_equipe(eqs, b.equipe) or "sem equipe"
        e = por_eq[nm]
        e["kg"] += _kg(pecas.get(b.codigo)) or 0
        e["pecas"] += 1
        e["tipo"] = (eqs.get(b.equipe) or {}).get("tipo", "")
        if b.homens and b.horas:
            e["hh"] += b.homens * b.horas
    # bitolas da lista
    bit: dict[str, float] = defaultdict(float)
    for a in db.scalars(select(AcoPeca).where(AcoPeca.codigo.in_(cods))) if cods else []:
        for it in a.itens or []:
            if not it.get("prot") and it.get("bitola"):
                bit[str(it["bitola"])] += float(it.get("kg") or 0)
    # armaduras prontas esperando fôrma
    esperando = []
    q = (select(Peca).join(Obra).where(Peca.fabricada.is_(False), Peca.hora_armacao.is_not(None), Obra.ativa.is_(True),
                                       Peca.hora_armacao >= datetime.combine(d - timedelta(days=60), time(0))))
    if leve:
        q = q.where(Peca.id < 0)
    for p in db.scalars(q):
        h = p.hora_armacao
        dd = dia_prod(h)
        if dd and dd <= d:
            esperando.append({"codigo": p.codigo, "peca": p.peca, "kg": _kg(p), "desde": f_d(dd), "dias": (d - dd).days})
    esperando.sort(key=lambda x: -x["dias"])
    return {"dia": d.isoformat(), "dia_txt": nome_dia(d), "alvo": f_d(alvo), "alvo_iso": alvo.isoformat(), "fonte": fonte,
            "tem_bip": tem_bip, "em_andamento": d >= hoje, "linhas": linhas, "adiantadas": adiantadas,
            "kpi": {"kg_tot": round(kg_tot, 2), "kg_ok": round(kg_ok, 2), "ppc_kg": (kg_ok / kg_tot) if kg_tot and not aguarda else None,
                    "n_ok": n_ok, "n_tot": n_tot, "ppc_n": (n_ok / n_tot) if n_tot and not aguarda else None,
                    "kg_esperando": round(sum(x["kg"] or 0 for x in esperando), 2), "n_esperando": len(esperando),
                    "kg_sem_peso": sum(1 for x in linhas if x["kg"] is None)},
            "equipes": sorted(({"nome": k, **v, "kg": round(v["kg"], 2), "kg_hh": (v["kg"] / v["hh"]) if v["hh"] else None}
                               for k, v in por_eq.items()), key=lambda e: -e["kg"]),
            "bitolas": sorted(({"bitola": k, "kg": round(v, 1)} for k, v in bit.items()), key=lambda b: _ordem_bitola(b["bitola"])),
            "sem_aco": sem_aco, "esperando": esperando[:40], "ocorrencias": dict(rd.ocorrencias or {}) if rd else {},
            "fechado": bool(rd and rd.fechado_em), "fechado_em": f_dh(local(rd.fechado_em)) if rd and rd.fechado_em else "",
            "fechado_por": rd.fechado_por if rd else "", "causas_lista": CAUSAS_ARM}


def _ordem_bitola(b: str) -> float:
    try:
        return float(str(b).replace(",", "."))
    except ValueError:
        return 999


# ---------------------------------------------------------------- RDF da qualidade
def qualidade(db: Session, d: date) -> dict:
    hoje = hoje_prod()
    lidas = etapas_lidas(db)
    tem_verif = "QUALIDADE" in lidas
    alvo = d - timedelta(days=2)
    conc = list(db.scalars(select(Peca).where(Peca.data_fabricacao == alvo)))
    bp = bips(db, {p.codigo for p in conc})
    lib = 0
    for p in conc:
        ls = [b for b in bp.get(p.codigo, {}).get("ACABAMENTO", []) if b.verif == "L" and (b.data_verif or b.quando)]
        if any((b.data_verif or b.quando).date() <= d for b in ls):
            lib += 1
    # fichas (verificações) registradas no dia, por etapa
    ini = datetime.combine(d, time(0))
    fim = ini + timedelta(days=1)
    fichas: dict[str, Counter] = defaultdict(Counter)
    for b in db.scalars(select(EtapaBip).where(EtapaBip.data_verif >= ini, EtapaBip.data_verif < fim)):
        fichas[NOME_ETAPA.get(b.etapa, b.etapa)][b.verif] += 1
    # esperando liberação: concretadas nos últimos 14 dias sem acabamento liberado
    recentes = list(db.scalars(select(Peca).where(Peca.data_fabricacao >= d - timedelta(days=14), Peca.data_fabricacao <= d)))
    bp2 = bips(db, {p.codigo for p in recentes})
    rej_ab: dict[str, list] = defaultdict(list)
    for x in db.scalars(select(Rejeicao).where(Rejeicao.liberada.is_(False), Rejeicao.codigo.in_({p.codigo for p in recentes}))) if recentes else []:
        rej_ab[x.codigo].append(x)
    nv_prog = naves_programadas(db, revisao_vigente(db, d), {p.codigo for p in recentes})
    esperando, tempos = [], []
    for p in recentes:
        ac = bp2.get(p.codigo, {}).get("ACABAMENTO", [])
        libs = [b for b in ac if b.verif == "L"]
        if libs:
            dl = min((b.data_verif or b.quando) for b in libs)
            if dl.date() <= d:
                tempos.append((dl.date() - p.data_fabricacao).days)
                continue
        if not tem_verif:
            continue
        if rej_ab.get(p.codigo):
            pend = "rejeitada: " + ", ".join(sorted({x.etapa for x in rej_ab[p.codigo]})) + " (aguarda tratamento)"
        elif not ac:
            pend = "acabamento sem bip"
        elif any(b.verif == "R" for b in ac):
            pend = "acabamento recusado"
        else:
            pend = "acabamento aguardando verificação"
        esperando.append({"codigo": p.codigo, "peca": p.peca, "nave": nave_da_forma(p.forma_fab) or nv_prog.get(p.codigo, ""),
                          "concretada": f_d(p.data_fabricacao), "espera": (d - p.data_fabricacao).days, "pendencia": pend})
    esperando.sort(key=lambda x: -x["espera"])
    from . import qualidade as ql
    rej_dia = [{"codigo": x.codigo, "peca": x.peca, "etapa": x.etapa, "item": x.item, "obs": x.obs, "status": x.status,
                "liberada": x.liberada} for x in db.scalars(select(Rejeicao).where(Rejeicao.data >= ini, Rejeicao.data < fim)) if ql.valida(x)]
    # peças com rejeição em aberto: o mesmo critério do módulo Qualidade
    n_abertas = sum(1 for (oid,) in db.execute(select(Rejeicao.obra_id).where(Rejeicao.obra_id.is_not(None)).distinct())
                    for x in ql.linhas(db, oid) if x["sit"] == "aberta")
    return {"dia": d.isoformat(), "dia_txt": nome_dia(d), "alvo": f_d(alvo), "tem_verif": tem_verif, "em_andamento": d >= hoje,
            "kpi": {"conc": len(conc), "lib": lib, "ppc": (lib / len(conc)) if conc and tem_verif else None,
                    "fichas": sum(sum(c.values()) for c in fichas.values()), "nc_abertas": n_abertas,
                    "tempo": (sum(tempos) / len(tempos)) if tempos else None},
            "fichas": [{"etapa": k, "liberadas": c["L"], "recusadas": c["R"], "outras": sum(c.values()) - c["L"] - c["R"]}
                       for k, c in sorted(fichas.items())],
            "esperando": esperando[:60], "n_esperando": len(esperando), "rejeicoes": rej_dia}


# ---------------------------------------------------------------- painel de PPC (semana)
def segunda(d: date) -> date:
    return d - timedelta(days=d.weekday())


def painel(db: Session, seg: date) -> dict:
    hoje = hoje_prod()
    dias = [seg + timedelta(days=k) for k in range(6)]
    lin: dict[str, dict] = {}

    def cel(chave, nome, onde, d, ok, n, link, andamento=False, txt=""):
        x = lin.setdefault(chave, {"nome": nome, "onde": onde, "dias": {}, "ok": 0, "n": 0})
        x["dias"][d.isoformat()] = {"ok": ok, "n": n, "ppc": (ok / n) if n and not andamento else None,
                                    "andamento": andamento, "link": link, "txt": txt}
        if not andamento:
            x["ok"] += ok
            x["n"] += n

    causas: Counter = Counter()
    causas_nave: dict[str, Counter] = defaultdict(Counter)
    # acumulado da semana (resumo gerencial): concretagem por nave, ocorrências e armação
    acc = {nv: {"prog": 0, "ok": 0, "vprog": 0.0, "vok": 0.0, "vconc": 0.0, "vfora": 0.0, "nfora": 0, "nconc": 0}
           for nv in NAVES + ["Total"]}
    oc_sem = {nv: {"min": 0, "paradas": [], "faltas": [], "alugados": [], "obs": []} for nv in NAVES + [ARM]}
    arm_sem = {"kg_ok": 0.0, "kg_tot": 0.0, "n_ok": 0, "n_tot": 0, "kg_dia": 0.0}
    dias_prod = 0
    pre = linhas_periodo(db, dias[0], min(dias[-1], hoje))
    for d in dias:
        if d > hoje:
            continue
        r = producao(db, d, "", pre.get(d))
        dias_prod += 1 if r["linhas"] else 0
        if not r["em_andamento"]:
            for x in r["linhas"]:
                if x["status"] in ("SEM INFORMAÇÃO", "PENDENTE"):
                    continue
                for k in (x["nave"], "Total"):
                    if k not in acc:
                        continue
                    a_ = acc[k]
                    a_["prog"] += x["qtd"]
                    a_["vprog"] += x["m3"]
                    if x["status"] == "NO PRAZO":
                        a_["ok"] += x["qtd"]
                        a_["vok"] += x["m3"]
                        if x["situacao"] == "concretou":
                            a_["vconc"] += x["m3"]
                            a_["nconc"] += x["qtd"]
            for x in r["fora"]:
                for k in (x["nave"], "Total"):
                    if k in acc:
                        acc[k]["vfora"] += x["m3"]
                        acc[k]["nfora"] += 1
                        acc[k]["vconc"] += x["m3"]
                        acc[k]["nconc"] += 1
        for nv, o in (r.get("ocorrencias") or {}).items():
            _soma_oc(oc_sem.get(nv), o, d)
        por_nave: dict[str, list] = defaultdict(list)
        for x in r["linhas"]:
            por_nave[x["nave"]].append(x)
            if not x["feito"] and x["status"] != "PENDENTE":
                c = x["causa"] or "Sem causa"
                causas[c] += x["qtd"]
                causas_nave[c][x["nave"] or "?"] += x["qtd"]
        for et in r["etapas"]:
            if et["etapa"] == "CONCRETAGEM" or et["n"] == 0 or et["sd"]:
                continue
            nm = {"CORTEDOBRA": ("Corte e dobra", "bip até D-2"), "FORMA": ("Fôrma pronta", "bip até D"),
                  "ACABAMENTO": ("Acabamento", "bip até D+1"), "QUALIDADE": ("Liberação qualidade", "acabamento liberado até D+2"),
                  "ARMACAO": ("Armação das programadas", "bip até D-1")}[et["etapa"]]
            cel(et["etapa"], nm[0], nm[1], d, et["ok"], et["n"], f"/rdf/producao?dia={d.isoformat()}", andamento=et["andamento"])
        for nv in NAVES:
            xs = [x for x in por_nave.get(nv, []) if x["status"] != "SEM INFORMAÇÃO"]
            if not xs:
                continue
            pend = any(x["status"] == "PENDENTE" for x in xs)
            cel("CONC_" + nv, f"Concretagem {nv}", "peças no prazo", d, sum(x["qtd"] for x in xs if x["status"] == "NO PRAZO"),
                sum(x["qtd"] for x in xs), f"/rdf/producao?dia={d.isoformat()}&nave={nv}", andamento=pend)
        a = armacao(db, d, leve=True)
        rd_a = rdf_dia(db, d, ARM)
        if rd_a:
            _soma_oc(oc_sem[ARM], rd_a.ocorrencias or {}, d)
        if not a["em_andamento"]:
            for k in ("kg_ok", "kg_tot", "n_ok", "n_tot"):
                arm_sem[k] += a["kpi"][k] or 0
            arm_sem["kg_dia"] += sum(e["kg"] for e in a["equipes"])
        if a["kpi"]["kg_tot"]:
            cel("ARM_KG", "Nave 4 · Armação (lista do armador)", "kg bipado no dia", d, a["kpi"]["kg_ok"], a["kpi"]["kg_tot"],
                f"/rdf/armacao?dia={d.isoformat()}", andamento=a["em_andamento"])
        # expedição e montagem do Plannix
        exp = list(db.scalars(select(Peca).where(Peca.data_carga == d)))
        if exp:
            cel("EXP", "Expedição", "carga programada × expedida", d, sum(1 for p in exp if p.data_expedida and p.data_expedida <= d),
                len(exp), "", andamento=d >= hoje)
        mon = list(db.scalars(select(Peca).where(Peca.data_plano_montagem == d)))
        if mon:
            cel("MON", "Montagem", "plano do Plannix × montada", d, sum(1 for p in mon if p.data_montada and p.data_montada <= d),
                len(mon), "", andamento=d >= hoje)
    ordem = ["CORTEDOBRA", "ARMACAO", "ARM_KG", "FORMA", "CONC_N1", "CONC_N2", "CONC_N3", "ACABAMENTO", "QUALIDADE", "EXP", "MON"]
    linhas = []
    for k in ordem:
        if k in lin:
            x = lin[k]
            x["ppc"] = (x["ok"] / x["n"]) if x["n"] else None
            x["chave"] = k
            linhas.append(x)
    tot = sum(causas.values()) or 1
    acum, pareto = 0, []
    for c, n in causas.most_common():
        acum += n
        pareto.append({"causa": c, "n": n, "acum": acum / tot, "naves": dict(causas_nave[c])})
    # reincidentes: concretadas na semana com 2 ou mais dias depois da 1ª data programada
    vig = revisao_vigente(db, min(hoje, dias[-1]))
    feitas = list(db.scalars(select(Peca).where(Peca.data_fabricacao >= dias[0], Peca.data_fabricacao <= dias[-1])))
    prim = primeira_programacao(db, vig, {p.codigo for p in feitas})
    reinc = sorted(({"codigo": p.codigo, "peca": p.peca, "programada": f_d(prim[p.codigo]), "concretada": f_d(p.data_fabricacao),
                     "atraso": (p.data_fabricacao - prim[p.codigo]).days, "forma": p.forma_fab}
                    for p in feitas if p.codigo in prim and (p.data_fabricacao - prim[p.codigo]).days >= 2),
                   key=lambda x: -x["atraso"])
    # disciplina de bip: registro no mesmo dia de produção da etapa
    ini = datetime.combine(dias[0], time(TURNO))
    fim = datetime.combine(dias[-1] + timedelta(days=1), time(TURNO))
    bs = [(b.quando, b.registro) for b in db.scalars(select(EtapaBip).where(EtapaBip.quando >= ini, EtapaBip.quando < fim))]
    com_reg = [(q, rg) for q, rg in bs if rg]
    mesmo = sum(1 for q, rg in com_reg if dia_prod(q) == dia_prod(rg))
    for a_ in acc.values():
        a_["ppc"] = a_["ok"] / a_["prog"] if a_["prog"] else None
        a_["ppc_vol"] = a_["vok"] / a_["vprog"] if a_["vprog"] else None
    arm_sem["ppc_kg"] = arm_sem["kg_ok"] / arm_sem["kg_tot"] if arm_sem["kg_tot"] else None
    arm_sem["ppc_n"] = arm_sem["n_ok"] / arm_sem["n_tot"] if arm_sem["n_tot"] else None
    return {"seg": seg.isoformat(), "titulo": f"Semana de {f_d(dias[0])} a {dias[-1]:%d/%m/%Y}",
            "acc": acc, "oc_sem": oc_sem, "arm_sem": arm_sem, "dias_prod": dias_prod,
            "dias": [{"iso": d.isoformat(), "txt": f"{DIAS[d.weekday()][:3].capitalize()} {d.day}", "futuro": d > hoje} for d in dias],
            "linhas": linhas, "pareto": pareto, "reincidentes": reinc[:20], "n_reinc": len(reinc),
            "disciplina": {"n": len(com_reg), "mesmo": mesmo, "pct": (mesmo / len(com_reg)) if com_reg else None},
            "ant": (seg - timedelta(days=7)).isoformat(), "prox": (seg + timedelta(days=7)).isoformat()}


# ---------------------------------------------------------------- PDF e e-mail
CSS_PDF = """
* {font-family: sans-serif;}
body {font-size: 8pt; color: #1d232b;}
h1 {font-size: 14pt; color: #1f3864; margin: 0;}
h2 {font-size: 10pt; color: #1f3864; margin: 8pt 0 3pt 0;}
p {margin: 2pt 0;}
table {border-collapse: collapse; width: 100%;}
th {background-color: #1f3864; color: #ffffff; font-size: 7pt; text-align: left; padding: 2pt 3pt;}
td {font-size: 7.5pt; padding: 2pt 3pt; border-bottom: 1px solid #d9dee5;}
.k {font-size: 12pt; font-weight: bold; color: #1f3864;}
.s {color: #5f6b7a; font-size: 7pt;}
.r {color: #b3261e; font-weight: bold;}
.g {color: #2e7d32; font-weight: bold;}
.a {color: #8a5a00; font-weight: bold;}
"""


def pdf(html: str) -> bytes:
    """PDF do RDF (A4 deitado) a partir de um HTML simples, com o PyMuPDF (leve: uma ou duas páginas)."""
    import pymupdf
    buf = io.BytesIO()
    story = pymupdf.Story(html=html, user_css=CSS_PDF)
    w = pymupdf.DocumentWriter(buf)
    caixa = pymupdf.paper_rect("a4-l")
    onde = caixa + (28, 28, -28, -28)
    mais = True
    while mais:
        dev = w.begin_page(caixa)
        mais, _ = story.place(onde)
        story.draw(dev)
        w.end_page()
    w.close()
    return buf.getvalue()


def email_pendente(db: Session) -> RDFDia | None:
    """Dia fechado com envio pedido e ainda não confirmado (no máximo 3 tentativas)."""
    for x in db.scalars(select(RDFDia).where(RDFDia.fechado_em.is_not(None), RDFDia.dia >= hoje_prod() - timedelta(days=30))
                        .order_by(RDFDia.dia, RDFDia.area)):
        e = x.envio or {}
        if e.get("pedido") and not e.get("ok") and int(e.get("tentativas") or 0) < 3:
            return x
    return None


def email_enviado(db: Session, ident: str, ok: bool, erro: str) -> bool:
    for x in db.scalars(select(RDFDia).where(RDFDia.fechado_em.is_not(None))):
        e = x.envio or {}
        if e.get("aguardando") == ident:
            x.envio = {**e, "aguardando": "", "ok": ok, "erro": (erro or "")[:300], "enviado": agora().isoformat(timespec="minutes")}
            db.commit()
            return True
    return False


def _soma_oc(dest: dict | None, o: dict, d: date) -> None:
    if dest is None or not o:
        return
    try:
        dest["min"] += int(o.get("parada_min") or 0)
    except ValueError:
        pass
    for k, campo in (("paradas", "parada_equip"), ("faltas", "faltas"), ("alugados", "alugados"), ("obs", "obs")):
        if o.get(campo):
            dest[k].append(f"{d:%d/%m}: {o[campo]}" + (f" ({o.get('parada_min')} min)" if k == "paradas" and o.get("parada_min") else ""))


def qualidade_semana(db: Session, seg: date) -> dict:
    """Peças concretadas na semana e a liberação delas pela qualidade (verificação do acabamento no Plannix), mais as
    rejeições abertas e tratadas na semana (mesmo critério do módulo Qualidade)."""
    from . import qualidade as ql
    fim = seg + timedelta(days=5)
    conc = list(db.scalars(select(Peca).where(Peca.data_fabricacao >= seg, Peca.data_fabricacao <= fim)))
    bp = bips(db, {p.codigo for p in conc})
    lib, lib_prazo, pend, agu, rec, sem_bip, tempos = 0, 0, 0, 0, 0, 0, []
    for p in conc:
        ac = [b for b in bp.get(p.codigo, {}).get("ACABAMENTO", []) if b.quando]
        libs = [b for b in ac if b.verif == "L"]
        if libs:
            dl = min((b.data_verif or b.quando) for b in libs).date()
            lib += 1
            tempos.append((dl - p.data_fabricacao).days)
            if dl <= p.data_fabricacao + timedelta(days=2):
                lib_prazo += 1
            continue
        ult = max(ac, key=lambda b: (b.data_verif or b.quando)) if ac else None
        if not ult:
            sem_bip += 1
        elif ult.verif == "R":
            rec += 1
        elif ult.verif == "P":
            pend += 1
        else:
            agu += 1
    ini, fim_dt = datetime.combine(seg, time(0)), datetime.combine(fim + timedelta(days=1), time(0))
    novas = {x.codigo for x in db.scalars(select(Rejeicao).where(Rejeicao.data >= ini, Rejeicao.data < fim_dt)) if ql.valida(x) and x.origem != "RECUSA"}
    tratadas = {x.codigo for x in db.scalars(select(Rejeicao).where(Rejeicao.data_liberada >= ini, Rejeicao.data_liberada < fim_dt)) if ql.valida(x)}
    n = len(conc)
    return {"conc": n, "m3": round(sum(p.volume or 0 for p in conc), 2), "lib": lib, "pct_lib": lib / n if n else None,
            "lib_prazo": lib_prazo, "pct_prazo": lib_prazo / n if n else None, "pend": pend, "agu": agu, "rec": rec,
            "sem_bip": sem_bip, "tempo": (sum(tempos) / len(tempos)) if tempos else None,
            "rej_novas": len(novas), "rej_tratadas": len(tratadas)}


def resumo_semana(db: Session, seg: date) -> dict:
    """Resumo gerencial da semana a partir dos RDFs: concretagem por nave, armação (Nave 4), qualidade, causas,
    atrasadas, ocorrências e disciplina de fechamento."""
    p = painel(db, seg)
    dias = [seg + timedelta(days=k) for k in range(6)]
    fechados = {(x.dia, x.area) for x in db.scalars(select(RDFDia).where(RDFDia.dia >= dias[0], RDFDia.dia <= dias[-1],
                                                                           RDFDia.fechado_em.is_not(None)))}
    esperados = set()
    for l in p["linhas"]:
        for iso, c in l["dias"].items():
            if l["chave"].startswith("CONC_") and not c["andamento"] and c["n"]:
                esperados.add((date.fromisoformat(iso), l["chave"][5:]))
            if l["chave"] == "ARM_KG" and not c["andamento"] and c["n"]:
                esperados.add((date.fromisoformat(iso), ARM))
    return {**p, "q": qualidade_semana(db, seg), "rdf_fechados": len(esperados & fechados), "rdf_esperados": len(esperados),
            "rdf_abertos": sorted((f"{NOMES_AREA.get(a, a)} {d:%d/%m}" for d, a in esperados - fechados)),
            "gerado": f_dh(agora())}
