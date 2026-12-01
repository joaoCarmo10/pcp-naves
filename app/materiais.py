"""Programação de materiais: o que é preciso para produzir as peças programadas num período (necessidade bruta).

Para cada peça programada e ainda não fabricada soma o que a ficha dela leva (mesma conta da ficha: complementos do
Plannix por unidade, itens a mais do técnico, ajustes do PCP, armação), mais aço protendido (taxa x volume) e concreto
(volume por classe). Item com quantidade "a conferir" vai para pendências, sem número.
"""
from __future__ import annotations

import io
from collections import defaultdict
from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import aco as ac
from . import cadastro as cad
from . import ficha as fch
from .models import ComplementoPeca, FichaFab, ItemProg, Peca, RevisaoProg


def calcular(db: Session, rev: RevisaoProg, de: date, ate: date) -> dict:
    itens = list(db.scalars(select(ItemProg).where(ItemProg.revisao_id == rev.id, ItemProg.data >= de, ItemProg.data <= ate)
                            .order_by(ItemProg.data, ItemProg.nave, ItemProg.forma)))
    cods = list({i.codigo for i in itens if i.codigo})
    pecas = {p.codigo: p for p in db.scalars(select(Peca).where(Peca.codigo.in_(cods or [""])))}
    comps = {c.codigo: c for c in db.scalars(select(ComplementoPeca).where(ComplementoPeca.codigo.in_(cods or [""])))}
    fichas = {f.codigo: f for f in db.scalars(select(FichaFab))}
    idx = cad.indice(db)
    acos = ac.por_bitola(db, cods)
    sem_bitola = 0
    mat: dict = {}
    pend, sem_cod, sem_compl, feitas = [], 0, set(), 0
    dias = sorted({i.data for i in itens})
    vistos: set = set()
    unidades = 0
    repetidas: list = []

    def soma(chave, fam, nome, un, desc, q, i, p):
        m = mat.setdefault(chave, {"familia": fam, "nome": nome, "un": un, "desc": desc, "total": 0.0,
                                   "dia": defaultdict(float), "pecas": [], "primeiro": i.data, "obras": {}})
        m["total"] += q
        m["dia"][i.data] += q
        m["primeiro"] = min(m["primeiro"], i.data)
        ob = (i.obra or "sem obra").strip()
        o = m["obras"].setdefault(ob, {"total": 0.0, "dia": defaultdict(float), "primeiro": i.data, "n": 0})
        o["total"] += q
        o["dia"][i.data] += q
        o["primeiro"] = min(o["primeiro"], i.data)
        m["pecas"].append({"data": i.data, "nave": i.nave, "forma": i.forma, "obra": i.obra, "peca": i.peca,
                           "codigo": i.codigo, "q": q})

    for i in itens:
        if not i.codigo:
            sem_cod += 1
            continue
        p = pecas.get(i.codigo)
        if not p:
            sem_cod += 1
            continue
        if p.fabricada:
            feitas += 1
            continue
        if i.codigo in vistos:            # a mesma unidade em dois dias do plano conta uma vez (a primeira)
            repetidas.append(f"{i.peca} {i.data:%d/%m}")
            continue
        vistos.add(i.codigo)
        n = i.qtd or 1                     # linha agrupada (ex.: PP5 ×2) leva o código de uma unidade: mesma ficha para todas
        unidades += n
        f = fichas.get(i.codigo)
        c = cad.de_peca(idx, p)
        comp = comps.get(i.codigo)
        if not comp:
            sem_compl.add(i.codigo)
        for fam, its, _ in fch.grupos_da_peca(db, p, c, dict(f.dados) if f else {}, comp):
            for x in its:
                q = x["efetivo"]
                if q is None:
                    if fam != "Armação":
                        pend.append({"data": i.data, "obra": i.obra, "peca": i.peca, "codigo": i.codigo, "item": x["nome"],
                                     "desc": x.get("desc", "")})
                    continue
                if not q:
                    continue
                if fam == "Armação":
                    frouxo = [a for a in acos.get(i.codigo, []) if not a["prot"] and a["kg"]]
                    if frouxo and x["usar"] is None:      # por bitola, do cadastro de armação (peça + complementos)
                        for a in frouxo:
                            r = ac.rotulo(a)
                            soma(f"Aço::{r}", "Aço", r, "kg", "armação da peça" if a["origem"] == "peca" else "armação dos complementos",
                                 a["kg"] * n, i, p)
                    else:
                        sem_bitola += 1
                        soma("Aço frouxo (armadura)", "Aço", "Aço frouxo sem bitola", "kg",
                             "peso total do Plannix (sem lista de armação no banco ou ajustado na ficha)", q * n, i, p)
                else:
                    soma(f"{fam}::{fch.nome_item(x['nome']).upper()}::{x.get('un') or 'un'}", fam, x["nome"],
                         x.get("un") or "un", x.get("desc", ""), q * n, i, p)
        vol = p.volume or p.vol_projeto or 0
        prot = [a for a in acos.get(i.codigo, []) if a["prot"] and a["kg"]]
        if prot:
            for a in prot:
                r = ac.rotulo(a)
                soma(f"Aço::{r}", "Aço", r, "kg", "cordoalha/fio da peça", a["kg"] * n, i, p)
        elif p.taxa_aco_prot and vol:
            soma("Aço protendido (cordoalha)", "Aço", "Aço protendido (cordoalha)", "kg",
                 f"taxa do Plannix x volume{(' · ' + p.modelo_protensao) if p.modelo_protensao else ''}", p.taxa_aco_prot * vol * n, i, p)
        if vol:
            classe = ((comp.dados or {}).get("concreto") if comp else "") or p.traco or "sem classe"
            soma(f"Concreto::{classe}", "Concreto", f"Concreto {classe}", "m³", "volume da peça", vol * n, i, p)
    ordem_fam = ["Aço", "Concreto"] + [f for f, _ in fch.FAMILIAS] + ["Outros"]
    lista = sorted(mat.values(), key=lambda m: (ordem_fam.index(m["familia"]) if m["familia"] in ordem_fam else 50,
                                                m["familia"], fch.chave_nat(m["nome"])))
    por_obra: dict = defaultdict(list)          # obra -> materiais (mesma ordem), com o total daquela obra
    for m in lista:
        for ob, o in m["obras"].items():
            por_obra[ob].append({**{k: m[k] for k in ("familia", "nome", "un", "desc")}, "total": o["total"], "dia": o["dia"],
                                 "primeiro": o["primeiro"], "pecas": [x for x in m["pecas"] if (x["obra"] or "sem obra").strip() == ob]})
    obras = sorted(por_obra, key=lambda ob: min(x["primeiro"] for x in por_obra[ob]))
    return {"por_obra": {ob: por_obra[ob] for ob in obras}, "materiais": lista, "dias": dias, "pend": pend, "sem_cod": sem_cod, "sem_compl": len(sem_compl),
            "pecas": unidades, "feitas": feitas, "sem_bitola": sem_bitola, "com_bitola": bool(acos), "repetidas": repetidas, "linhas": len(itens)}


def excel(r: dict, titulo: str) -> bytes:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter
    wb = Workbook()
    ws = wb.active
    ws.title = "Resumo"
    neg, cab = Font(name="Arial", bold=True), PatternFill("solid", fgColor="1F4E8C")
    ws["A1"] = titulo
    ws["A1"].font = Font(name="Arial", bold=True, size=13)
    ws["A2"] = (f"{r['pecas']} peças programadas a fazer · necessidade bruta (sem estoque) · "
                f"{len(r['pend'])} item(ns) a conferir na aba Pendências")
    ws["A2"].font = Font(name="Arial", italic=True, size=9)
    h = ["Família", "Material", "Descrição", "Un", "Total", "Primeiro uso"] + [d.strftime("%d/%m") for d in r["dias"]] + ["Pedido feito"]
    for k, t in enumerate(h, 1):
        c = ws.cell(4, k, t)
        c.font, c.fill, c.alignment = Font(name="Arial", bold=True, color="FFFFFF"), cab, Alignment(horizontal="center")
    for n, m in enumerate(r["materiais"], 5):
        vals = [m["familia"], m["nome"], m["desc"], m["un"], round(m["total"], 2), m["primeiro"].strftime("%d/%m/%Y")]
        vals += [round(m["dia"].get(d, 0), 2) or None for d in r["dias"]] + [""]
        for k, v in enumerate(vals, 1):
            ws.cell(n, k, v).font = Font(name="Arial", bold=(k == 5))
    for k, w in enumerate([16, 30, 34, 6, 10, 12] + [8] * len(r["dias"]) + [12], 1):
        ws.column_dimensions[get_column_letter(k)].width = w
    ws.freeze_panes = "C5"
    wo = wb.create_sheet("Por obra")
    ho = ["Obra", "Família", "Material", "Descrição", "Un", "Total", "Primeiro uso"] + [d.strftime("%d/%m") for d in r["dias"]] + ["Pedido feito"]
    for k, t in enumerate(ho, 1):
        c = wo.cell(1, k, t)
        c.font, c.fill, c.alignment = Font(name="Arial", bold=True, color="FFFFFF"), cab, Alignment(horizontal="center")
    n = 2
    for ob, ms in r["por_obra"].items():
        c = wo.cell(n, 1, ob)
        c.font, c.fill = Font(name="Arial", bold=True), PatternFill("solid", fgColor="EEF2F8")
        for k in range(2, len(ho) + 1):
            wo.cell(n, k).fill = PatternFill("solid", fgColor="EEF2F8")
        n += 1
        for m in ms:
            vals = [ob, m["familia"], m["nome"], m["desc"], m["un"], round(m["total"], 2), m["primeiro"].strftime("%d/%m/%Y")]
            vals += [round(m["dia"].get(d, 0), 2) or None for d in r["dias"]] + [""]
            for k, v in enumerate(vals, 1):
                wo.cell(n, k, v).font = Font(name="Arial", bold=(k == 6))
            n += 1
    for k, w in enumerate([28, 16, 30, 30, 6, 10, 12] + [8] * len(r["dias"]) + [12], 1):
        wo.column_dimensions[get_column_letter(k)].width = w
    wo.freeze_panes = "D2"
    wo.auto_filter.ref = f"A1:{get_column_letter(len(ho))}{max(n - 1, 1)}"
    d2 = wb.create_sheet("Detalhe por peça")
    h2 = ["Data", "Nave", "Fôrma", "Obra", "Peça", "Código", "Família", "Material", "Qtd", "Un"]
    for k, t in enumerate(h2, 1):
        c = d2.cell(1, k, t)
        c.font, c.fill = Font(name="Arial", bold=True, color="FFFFFF"), cab
    n = 2
    for m in r["materiais"]:
        for x in m["pecas"]:
            for k, v in enumerate([x["data"].strftime("%d/%m/%Y"), x["nave"], x["forma"], x["obra"], x["peca"], x["codigo"],
                                   m["familia"], m["nome"], round(x["q"], 3), m["un"]], 1):
                d2.cell(n, k, v).font = Font(name="Arial")
            n += 1
    for k, w in enumerate([11, 6, 22, 30, 12, 12, 16, 30, 8, 6], 1):
        d2.column_dimensions[get_column_letter(k)].width = w
    d2.freeze_panes = "A2"
    d2.auto_filter.ref = f"A1:J{max(n - 1, 1)}"
    p3 = wb.create_sheet("Pendências")
    for k, t in enumerate(["Data", "Obra", "Peça", "Código", "Item", "Por quê"], 1):
        c = p3.cell(1, k, t)
        c.font, c.fill = Font(name="Arial", bold=True, color="FFFFFF"), cab
    for n, x in enumerate(r["pend"], 2):
        for k, v in enumerate([x["data"].strftime("%d/%m/%Y"), x["obra"], x["peca"], x["codigo"], x["item"], x["desc"]], 1):
            p3.cell(n, k, v).font = Font(name="Arial")
    for k, w in enumerate([11, 30, 12, 12, 24, 60], 1):
        p3.column_dimensions[get_column_letter(k)].width = w
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()
