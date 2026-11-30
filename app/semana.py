"""Quadro virtual da próxima semana e o e-mail de sábado.

A semana atual é imutável. A próxima semana é recalculada a partir do plano principal (revisão vigente):
1. peça da semana atual ou da passada que passou do dia e não foi fabricada entra na frente da semana seguinte, na fôrma
   em que estava, a mais antiga primeiro;
2. o planejado da semana seguinte vem depois, na ordem do plano; o que não cabe escorre para o dia seguinte e, no fim
   da semana, vai para "não coube";
3. cada fôrma segue o padrão do plano: só produz nos dias da semana em que o plano principal a usa (ex.: F3 seg/ter/qua),
   uma seção por dia, capacidade, sábado só se liberado. O quadro não inventa peça nova: célula que o plano deixou vazia
   continua vazia.
O resultado fica numa revisão rascunho própria (não vale para PxR, status das plantas nem armação).
O e-mail sai pelo Outlook do notebook da fábrica: o script pergunta ao app se há envio pendente e confirma o envio.
"""
from __future__ import annotations

import base64
import json
import secrets
from collections import defaultdict
from datetime import date, datetime, timedelta

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from . import formas as fm
from . import planejar as pl
from . import programacao as pg
from .models import Config, Forma, ItemProg, Peca, RevisaoProg
from .plannix import BAHIA

NOME = "VIRTUAL · Próxima semana"
CFG_EMAIL = "email_semana"


def semanas(hoje: date) -> tuple[date, date, date]:
    """(segunda da semana atual, segunda da próxima, sábado da próxima). Domingo conta como fim da semana que passou."""
    seg_a = hoje - timedelta(days=hoje.weekday())
    seg_p = seg_a + timedelta(days=7)
    return seg_a, seg_p, seg_p + timedelta(days=5)


def virtual(db: Session) -> RevisaoProg | None:
    return db.scalar(select(RevisaoProg).where(RevisaoProg.nome == NOME))


def _ocupa(f: Forma | None, i: ItemProg) -> float:
    if not f or f.tipo == "unidade":
        return i.qtd or 1
    return (i.comprimento or 0) * (i.qtd or 1)


def gerar(db: Session, hoje: date | None = None) -> RevisaoProg | None:
    hoje = hoje or pl.hoje_bahia()
    base = pg.revisao_atual(db)
    if not base:
        return None
    seg_a, seg_p, sab_p = semanas(hoje)
    fim_de_semana = hoje.weekday() >= 5          # sábado/domingo: a semana atual inteira já passou
    v = virtual(db)
    if not v:
        v = RevisaoProg(nome=NOME, rascunho=True)
        db.add(v)
        db.flush()
    db.execute(delete(ItemProg).where(ItemProg.revisao_id == v.id))

    desde = seg_a - timedelta(days=7)          # atrasadas da semana passada também (ex.: qui/sex/sáb que não saíram)
    itens = list(db.scalars(select(ItemProg).where(ItemProg.revisao_id == base.id, ItemProg.data >= desde)
                            .order_by(ItemProg.data, ItemProg.id)))
    cods = [i.codigo for i in itens if i.codigo]
    fab = {c for (c,) in db.execute(select(Peca.codigo).where(Peca.fabricada.is_(True), Peca.codigo.in_(cods or [""])))}
    vivos = [i for i in itens if not (i.codigo and i.codigo in fab)]

    def ainda_na_semana(i):          # dia de hoje em diante desta semana: continua onde está
        return seg_a <= i.data < seg_p and i.data >= hoje and not fim_de_semana

    futuro = {i.codigo for i in vivos if i.codigo and (i.data >= seg_p or ainda_na_semana(i))}
    atrasadas = [i for i in vivos if i.codigo and i.data < seg_p and not ainda_na_semana(i) and i.codigo not in futuro]
    vistos: set[str] = set()
    atrasadas = [i for i in atrasadas if not (i.codigo in vistos or vistos.add(i.codigo))]
    planejadas = [i for i in vivos if seg_p <= i.data <= sab_p]

    def copia(i: ItemProg, d: date, obs: str | None = None) -> ItemProg:
        n = ItemProg(revisao_id=v.id, data=d, nave=i.nave, forma=i.forma, obra=i.obra, peca=i.peca, codigo=i.codigo,
                     produto=i.produto, secao=i.secao, comprimento=i.comprimento, qtd=i.qtd, volume=i.volume, tipo=i.tipo,
                     obs=(obs if obs is not None else i.obs or "")[:300])
        db.add(n)
        return n

    # o resto da semana atual e o que vem depois da próxima entram só para a lista de pendentes não puxá-los de novo
    for i in vivos:
        if ainda_na_semana(i) or i.data > sab_p:
            copia(i, i.data)

    formas = list(db.scalars(select(Forma).order_by(Forma.nave, Forma.y, Forma.x)))
    cache: dict[str, Forma | None] = {}

    def forma_de(i):
        if i.forma not in cache:
            cache[i.forma] = next((f for f in formas if i.forma and fm.item_e_da_forma(i.forma, f)), None)
        return cache[i.forma]

    from . import premissas as pm
    paradas = [pr for pr in pm.ativas(db) if pr.tipo == "parar_forma"]
    dias = pl.dias_uteis(db, [seg_p + timedelta(days=k) for k in range(6)])
    # padrão de cada fôrma: dias da semana em que o plano principal a usa (inclusive peças já feitas), da semana
    # passada até a seguinte à próxima
    padrao: dict = defaultdict(set)
    for i in db.scalars(select(ItemProg).where(ItemProg.revisao_id == base.id, ItemProg.data >= seg_a - timedelta(days=7),
                                               ItemProg.data <= sab_p + timedelta(days=7))):
        f0 = forma_de(i)
        if f0:
            padrao[f0.id].add(i.data.weekday())
    por_forma: dict = defaultdict(lambda: ([], []))
    for i in atrasadas:
        por_forma[forma_de(i)][0].append(i)
    for i in planejadas:
        por_forma[forma_de(i)][1].append(i)

    nao_coube, empurradas, n_atr = [], 0, 0
    for f, (atr, plan) in por_forma.items():
        if f is None:                                  # fôrma fora do cadastro: atrasada vai para segunda, resto fica
            for i in atr:
                copia(i, dias[0] if dias else seg_p, f"Atrasada de {i.data:%d/%m}")
                n_atr += 1
            for i in plan:
                copia(i, i.data)
            continue
        if not atr:                                   # nada atrasado nesta fôrma: o plano fica como você fez
            for i in plan:
                copia(i, i.data)
            continue
        dd = [d for d in dias if f.vigente(d) and not pl.parada(paradas, f, d) and pl.capacidade(f, d) > 0
              and (not padrao[f.id] or d.weekday() in padrao[f.id])]
        usado = defaultdict(float)
        secao: dict = {}
        k = 0
        for i in atr + plan:
            e_atr = i in atr
            j = k if e_atr else max(k, next((x for x, d in enumerate(dd) if d >= i.data), len(dd)))
            ocupa = _ocupa(f, i)
            while j < len(dd):
                d = dd[j]
                cap = pl.capacidade(f, d)
                sec_ok = not e_atr or not secao.get(d) or not i.secao or secao[d].upper() == i.secao.upper()
                if sec_ok and (usado[d] + ocupa <= cap + 1e-6 or usado[d] == 0):
                    break
                j += 1
            if j >= len(dd):
                nao_coube.append({"obra": i.obra, "peca": i.peca, "forma": f.nome, "de": i.data.strftime("%d/%m"),
                                  "atrasada": e_atr, "codigo": i.codigo})
                continue
            d = dd[j]
            usado[d] += ocupa
            secao.setdefault(d, i.secao or "")
            k = j
            if e_atr:
                copia(i, d, f"Atrasada de {i.data:%d/%m}")
                n_atr += 1
            elif d != i.data:
                copia(i, d, f"Empurrada de {i.data:%d/%m}" + (f" · {i.obs}" if i.obs else ""))
                empurradas += 1
            else:
                copia(i, d)
    db.flush()
    auto = {"n": 0}
    db.execute(delete(ItemProg).where(ItemProg.revisao_id == v.id, (ItemProg.data > sab_p) | (ItemProg.data < seg_p)))
    v.inicio, v.fim = seg_p, sab_p
    v.relatorio = {"fim": sab_p.isoformat(), "base": base.nome, "base_id": base.id,
                   "gerado": datetime.now(BAHIA).strftime("%d/%m/%Y %H:%M"), "semana_atual": seg_a.isoformat(),
                   "atrasadas": n_atr, "empurradas": empurradas, "auto": auto.get("n", 0), "nao_coube": nao_coube}
    db.commit()
    return v


def usar(db: Session) -> int:
    """O quadro virtual passa a ser o plano da próxima semana na revisão principal (substitui só aqueles dias)."""
    v, base = virtual(db), pg.revisao_atual(db)
    if not v or not base or not v.inicio:
        return 0
    db.execute(delete(ItemProg).where(ItemProg.revisao_id == base.id, ItemProg.data >= v.inicio, ItemProg.data <= v.fim))
    n = 0
    for i in db.scalars(select(ItemProg).where(ItemProg.revisao_id == v.id)):
        obs = "Autopreenchido (proxima semana)" if (i.obs or "").startswith("Autopreenchido") else i.obs
        db.add(ItemProg(revisao_id=base.id, data=i.data, nave=i.nave, forma=i.forma, obra=i.obra, peca=i.peca, codigo=i.codigo,
                        produto=i.produto, secao=i.secao, comprimento=i.comprimento, qtd=i.qtd, volume=i.volume, tipo=i.tipo, obs=obs))
        n += 1
    base.fim = max(x for x in [base.fim, v.fim] if x)
    db.commit()
    return n


# ---------------------------------------------------------------- e-mail (enviado pelo Outlook do notebook)
def config(db: Session) -> dict:
    c = db.get(Config, CFG_EMAIL)
    d = json.loads(c.valor) if c and c.valor else {}
    d.setdefault("para", [])
    d.setdefault("teste_para", "")
    d.setdefault("pedido_teste", False)
    d.setdefault("envios", [])
    return d


def gravar_config(db: Session, d: dict) -> None:
    c = db.get(Config, CFG_EMAIL) or Config(chave=CFG_EMAIL)
    c.valor = json.dumps(d, ensure_ascii=False)
    db.add(c)
    db.commit()


def enderecos(txt: str) -> list[str]:
    import re
    return [e for e in dict.fromkeys(x.strip() for x in re.split(r"[;,\s]+", txt or "")) if re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", e)]


def pendente(db: Session, agora: datetime | None = None) -> dict | None:
    """O que o notebook deve enviar agora: teste pedido na tela, ou o e-mail da semana (sábado a partir das 12:00 e
    domingo, se o notebook estava desligado no sábado), uma vez por semana."""
    agora = agora or datetime.now(BAHIA).replace(tzinfo=None)
    c = config(db)
    _, seg_p, _ = semanas(agora.date())
    if c["pedido_teste"] and (c["teste_para"] or c["para"]):
        return {"teste": True, "para": enderecos(c["teste_para"]) or c["para"], "semana": seg_p.isoformat()}
    hora_ok = (agora.weekday() == 5 and agora.hour >= 12) or agora.weekday() == 6
    ja = any(e.get("semana") == seg_p.isoformat() and e.get("ok") and not e.get("teste") for e in c["envios"])
    if hora_ok and not ja and c["para"]:
        return {"teste": False, "para": c["para"], "semana": seg_p.isoformat()}
    return None


def montar_email(db: Session, tpl, teste: bool) -> dict:
    from . import planilha_prog
    v = gerar(db)
    rel = v.relatorio or {}
    dias = pl.dias_periodo(v.inicio, v.fim)
    q = pl.quadro(db, v, dias)
    resumo = resumo_semana(db, v, dias)
    html = tpl.get_template("email_semana.html").render(v=v, rel=rel, q=q, dias=dias, resumo=resumo, teste=teste,
                                                         DIAS=["seg", "ter", "qua", "qui", "sex", "sáb", "dom"])
    xlsx = planilha_prog.gerar(db, v, v.inicio)
    assunto = f"{'[TESTE] ' if teste else ''}Planejamento da semana {v.inicio:%d/%m} a {v.fim:%d/%m} · PCP Naves"
    return {"assunto": assunto, "html": html, "anexo": base64.b64encode(xlsx).decode(),
            "anexo_nome": f"Programacao_Producao_{v.inicio:%d-%m}_a_{v.fim:%d-%m}.xlsx"}


def resumo_semana(db: Session, v: RevisaoProg, dias: list[date]) -> dict:
    """Peças e metros por nave e dia, para o corpo do e-mail e a tela."""
    itens = list(db.scalars(select(ItemProg).where(ItemProg.revisao_id == v.id)))
    por = defaultdict(lambda: {"pecas": 0, "m": 0.0})
    tot = defaultdict(lambda: {"pecas": 0, "m": 0.0, "vol": 0.0})
    for i in itens:
        x = por[(i.nave or "-", i.data)]
        x["pecas"] += i.qtd or 1
        x["m"] += (i.comprimento or 0) * (i.qtd or 1)
        t = tot[i.nave or "-"]
        t["pecas"] += i.qtd or 1
        t["m"] += (i.comprimento or 0) * (i.qtd or 1)
        t["vol"] += i.volume or 0
    return {"por": por, "tot": dict(sorted(tot.items())), "naves": sorted(tot)}


def novo_id() -> str:
    return secrets.token_hex(8)
