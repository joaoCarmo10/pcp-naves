"""Aço por bitola das peças, lido do banco do Plannix pelo notebook (aco.sql)."""
from __future__ import annotations

import io
import re
from collections import defaultdict
from datetime import datetime

import pandas as pd
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from .models import AcoPeca, Peca


def _f(v) -> float:
    try:
        return float(str(v).replace(",", ".")) if str(v).strip() not in ("", "-") else 0.0
    except ValueError:
        return 0.0


def bitola_txt(b: str) -> str:
    """'10.0' / '10,00' / '10' -> 'Ø10,0'; cordoalha '12.7' -> 'Ø12,7'; texto livre fica como veio."""
    b = (b or "").strip()
    try:
        x = float(b.replace(",", "."))
        return f"Ø{x:.1f}".replace(".", ",")
    except ValueError:
        return b or "sem bitola"


def rotulo(x: dict) -> str:
    tipo = (x.get("tipo") or "").strip() or ("Protendido" if x.get("prot") else "Aço")
    return f"{tipo} {bitola_txt(x.get('bitola'))}"


def importar(db: Session, conteudo: bytes) -> dict:
    df = pd.read_csv(io.StringIO(conteudo.decode("latin-1")), sep="\t", dtype=str, keep_default_na=False, quoting=3)
    faltam = {"Código", "Bitola", "Peso (kg)"} - set(df.columns)
    if faltam:
        raise ValueError("Arquivo de aço sem as colunas: " + ", ".join(sorted(faltam)))
    g: dict = {}
    total_pc: dict = {}
    for r in df.to_dict("records"):
        cod = str(r["Código"]).strip()
        if not re.fullmatch(r"\d+", cod):
            continue
        x = g.setdefault(cod, {"sigla": str(r.get("Sigla Obra", "")).strip()[:10], "peca": str(r.get("Peça", "")).strip()[:60], "itens": []})
        prot = str(r.get("Protendido", "")).strip().upper() in ("S", "SIM", "1", "T", "TRUE")
        x["itens"].append({"origem": str(r.get("Origem", "peca")).strip() or "peca", "tipo": str(r.get("Tipo aço", "")).strip(),
                           "bitola": str(r.get("Bitola", "")).strip(), "produto": str(r.get("Produto", "")).strip()[:60],
                           "prot": prot, "un": str(r.get("Un", "")).strip(), "kg": round(_f(r.get("Peso (kg)")), 3),
                           "kgq": round(_f(r.get("Peso x qtd")), 3),
                           "compr": round(_f(r.get("Comprimento")), 3), "pos": int(_f(r.get("Posições"))),
                           "qtd": _f(r.get("Qtd")) if str(r.get("Qtd", "")).strip() else None})
        total_pc[cod] = _f(r.get("Peso total peça"))
    # PESO do Plannix: total da posição ou de uma barra? Fica o que bate com o peso de aço da peça
    modo = "peso"
    if any(i.get("kgq") for x in g.values() for i in x["itens"]):
        a, b = conferir(db, g, "kg"), conferir(db, g, "kgq")
        if b["conf_ok"] > a["conf_ok"]:
            modo = "peso x qtd"
            for x in g.values():
                for i in x["itens"]:
                    i["kg"] = i["kgq"]
    db.execute(delete(AcoPeca))
    agora = datetime.now()
    for cod, x in g.items():
        db.add(AcoPeca(codigo=cod, sigla=x["sigla"], peca=x["peca"], itens=x["itens"], atualizado_em=agora))
    db.flush()
    conf = conferir(db, g)
    db.commit()
    return {"modo": modo, "pecas": len(g), "linhas": int(len(df)), "bitolas": sorted({rotulo(i) for x in g.values() for i in x["itens"]}), **conf}


def conferir(db: Session, g: dict, campo: str = "kg") -> dict:
    """Soma do aço frouxo da peça (por bitola) contra o peso de aço que o app já tinha do Plannix, por unidade."""
    pes = dict(db.execute(select(Peca.codigo, Peca.peso_aco_frouxo).where(Peca.peso_aco_frouxo.is_not(None))).all())
    ok = dif = 0
    ex = []
    for cod, x in g.items():
        ref = pes.get(cod)
        if not ref:
            continue
        soma = sum(i.get(campo) or 0 for i in x["itens"] if i["origem"] == "peca" and not i["prot"])
        if abs(soma - ref) <= max(0.5, 0.01 * ref):
            ok += 1
        else:
            dif += 1
            if len(ex) < 8:
                ex.append(f"{x['sigla']} {x['peca']}: {soma:.1f} x {ref:.1f} kg")
    return {"conf_ok": ok, "conf_dif": dif, "conf_ex": ex}


def por_bitola(db: Session, codigos: list[str]) -> dict[str, list]:
    return {a.codigo: a.itens for a in db.scalars(select(AcoPeca).where(AcoPeca.codigo.in_(codigos or [""])))}


def resumo_ficha(itens: list) -> str:
    """'CA-50 Ø10,0: 40,2 kg · CA-60 Ø5,0: 3,1 kg' (aço frouxo da peça, sem complemento)."""
    s = defaultdict(float)
    for i in itens or []:
        if not i.get("prot") and i.get("origem", "peca") == "peca":
            s[rotulo(i)] += i.get("kg") or 0
    return " · ".join(f"{k}: {v:.1f} kg".replace(".", ",") for k, v in sorted(s.items(), key=lambda kv: -kv[1]) if v)


def cordoalhas(itens: list, comprimento_m: float | None) -> list[dict]:
    """Cabos de protensão da peça (aço protendido do Plannix), por bitola: quantidade de cabos e produto.
    Quantidade = soma das quantidades das posições do Plannix; sem ela, fica em branco (nunca estimada)."""
    out: dict[str, dict] = {}
    for i in itens or []:
        if not i.get("prot") or i.get("origem", "peca") != "peca":
            continue
        b = str(i.get("bitola") or "").strip()
        x = out.setdefault(b, {"bitola": b, "produto": i.get("produto") or "", "tipo": i.get("tipo") or "", "n": 0, "exato": True, "falha": False})
        try:
            q = float(i["qtd"]) if i.get("qtd") else None
        except (TypeError, ValueError):
            q = None
        if q:
            x["n"] += q
            continue
        # sem a quantidade do Plannix não dá para calcular: o comprimento do Plannix não é por cabo (dava 9 onde o
        # projeto tem 3). Fica em branco até a leitura com a quantidade (aco.sql da atualização 19).
        x["exato"] = False
        x["falha"] = True
    return [{"bitola": bitola_txt(x["bitola"]), "produto": x["produto"], "tipo": x["tipo"], "n": None if x["falha"] or not x["n"] else int(round(x["n"])),
             "exato": x["exato"]} for x in out.values()]


def tipos_aco(itens: list) -> list[dict]:
    """Aço frouxo da peça por tipo (CA-50, CA-60...): bitolas e kg, como vem do Plannix."""
    out: dict[str, dict] = {}
    for i in itens or []:
        if i.get("prot") or i.get("origem", "peca") != "peca":
            continue
        t = (i.get("tipo") or "").strip() or "sem tipo"
        x = out.setdefault(t, {"tipo": t, "kg": 0.0, "bitolas": set()})
        try:
            x["kg"] += float(i.get("kg") or 0)
        except (TypeError, ValueError):
            pass
        if i.get("bitola"):
            x["bitolas"].add(str(i["bitola"]))
    res = []
    for x in sorted(out.values(), key=lambda x: x["tipo"]):
        bs = sorted(x["bitolas"], key=lambda b: float(b.replace(",", ".")) if b.replace(",", ".").replace(".", "", 1).isdigit() else 999)
        res.append({"tipo": x["tipo"], "kg": round(x["kg"], 1), "bitolas": [bitola_txt(b) for b in bs]})
    return res
