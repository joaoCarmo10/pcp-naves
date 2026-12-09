"""Estoque de aço lido do Plannix (estoque.sql): entradas cadastradas (certificados), movimentos, saldos gravados e
consumo das peças cortadas. O app guarda o arquivo como veio e monta o resumo por aço na hora de mostrar."""
from __future__ import annotations

import io
import json
import re
from collections import Counter, defaultdict
from datetime import datetime, timedelta

import pandas as pd
from sqlalchemy.orm import Session

from .models import Config

FONTES = ("CERT", "MOV", "SALDO", "MINMAX", "CONSUMO", "VINC")


def _grava(db: Session, k: str, v: str) -> None:
    c = db.get(Config, k) or Config(chave=k)
    c.valor = v
    db.add(c)


def _cfg(db: Session, k: str) -> str:
    c = db.get(Config, k)
    return c.valor if c else ""


def _f(x) -> float:
    try:
        return float(str(x).replace(",", ".")) if str(x).strip() not in ("", "None", "nan") else 0.0
    except ValueError:
        return 0.0


def _d(x) -> datetime | None:
    s = str(x or "").strip()
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(s[:16] if " " in s else s[:10], fmt)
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
    cont = Counter(r["Fonte"] for r in linhas)
    _grava(db, "estoque_raw", conteudo.decode("latin-1"))
    return {"linhas": len(linhas), "por_fonte": dict(cont)}


def _bitola(b: str) -> str:
    b = (b or "").strip().replace(",", ".")
    try:
        v = float(b)
        return f"Ø{v:.1f}".replace(".", ",")
    except ValueError:
        return b


def _nome(tipo: str, bitola: str) -> str:
    t = re.sub(r"\s+", "", (tipo or "").upper())
    t = re.sub(r"^CA(\d)", r"CA-\1", t)
    return (t + " " + _bitola(bitola)).strip()


def _mat(r: dict, via: str) -> str:
    """Nome do aço da linha pelo caminho escolhido: QD (QDTIPOMATERIAL -> PJACO), ACO (PJACO direto) ou CONV."""
    pares = {"QD": ("QD tipo aço", "QD bitola"), "ACO": ("Aço tipo", "Aço bitola"), "CONV": ("Conv tipo", "Conv bitola")}
    ordem = [via] + [v for v in ("QD", "ACO", "CONV") if v != via]
    for v in ordem:
        t, b = r.get(pares[v][0], ""), r.get(pares[v][1], "")
        if t or b:
            return _nome(t, b)
        if v == via and via != "QD":
            break
    return f"material {r.get('Tipo material', '')}{r.get('Cod material', '')}".strip()


def _sinal(mov: str) -> int:
    m = (mov or "").strip().upper()
    if m[:1] in ("E", "C", "+") or m.startswith("ENT"):
        return 1
    if m[:1] in ("S", "B", "-", "R") or m.startswith("SAI"):
        return -1
    return 0


def resumo(db: Session) -> dict | None:
    raw = _cfg(db, "estoque_raw")
    if not raw:
        return None
    linhas = ler(raw.encode("latin-1"))
    por = defaultdict(list)
    for r in linhas:
        por[r["Fonte"]].append(r)
    diag: dict = {"por_fonte": {k: len(v) for k, v in por.items()}}

    # caminho do código de material nos movimentos/saldos: confere com o certificado ligado ao movimento
    cert_cod = {r["Certificado"]: r for r in por["CERT"] if r.get("Certificado")}
    votos = Counter()
    for r in por["MOV"]:
        c = cert_cod.get(r.get("Certificado", ""))
        if not c:
            continue
        if r["Cod material"] == c["Cod material"]:
            votos["QD"] += 1
        if _nome(r.get("Aço tipo"), r.get("Aço bitola")) == _nome(c.get("QD tipo aço"), c.get("QD bitola")) and r.get("Aço tipo"):
            votos["ACO"] += 1
    if votos:
        via = votos.most_common(1)[0][0]
    else:
        qd = sum(1 for r in por["MOV"] + por["SALDO"] if r.get("QD tipo aço"))
        ac = sum(1 for r in por["MOV"] + por["SALDO"] if r.get("Aço tipo"))
        via = "QD" if qd >= ac else "ACO"
    diag["via"] = via
    diag["votos"] = dict(votos)
    diag["mov_codigos"] = dict(Counter(r.get("Mov", "") or "(vazio)" for r in por["MOV"]))
    diag["tipo_material"] = {f: dict(Counter(r.get("Tipo material", "") or "(vazio)" for r in por[f])) for f in ("CERT", "MOV", "SALDO", "MINMAX")}
    diag["unidades"] = dict(Counter(r.get("Unidade", "") or "(vazio)" for r in por["CERT"] + por["MOV"] + por["SALDO"]))
    datas = [d for d in (_d(r.get("Data")) for r in por["CERT"] + por["MOV"]) if d]
    diag["periodo"] = [min(datas).strftime("%d/%m/%Y"), max(datas).strftime("%d/%m/%Y")] if datas else None

    M: dict[str, dict] = {}

    def m(nome: str) -> dict:
        return M.setdefault(nome, {"aco": nome, "ent": 0.0, "n_ent": 0, "ult_ent": None, "d0": None, "mov": defaultdict(float),
                                   "mov_ent": 0.0, "mov_sai": 0.0, "mov_outro": 0.0, "saldo": None, "saldo_data": None,
                                   "min": None, "max": None, "cons": [0.0, 0.0, 0.0], "cons30": [0.0, 0.0, 0.0], "vinc": [0.0, 0.0, 0.0],
                                   "un": set(), "notas": []})

    for r in por["CERT"]:
        x, d = m(_mat(r, "QD")), _d(r.get("Data"))
        x["ent"] += _f(r.get("Qtde")); x["n_ent"] += 1
        if d:
            x["ult_ent"] = max(x["ult_ent"] or d, d); x["d0"] = min(x["d0"] or d, d)
        if r.get("Unidade"):
            x["un"].add(r["Unidade"])
        x["notas"].append({"data": d.strftime("%d/%m/%Y") if d else "", "qtde": _f(r.get("Qtde")), "nota": r.get("Nota", ""),
                           "cert": r.get("Certificado", ""), "status": r.get("Mov", ""), "un": r.get("Unidade", "")})
    for r in por["MOV"]:
        x, q = m(_mat(r, via)), _f(r.get("Qtde"))
        x["mov"][r.get("Mov", "") or "(vazio)"] += q
        s = _sinal(r.get("Mov", ""))
        x["mov_ent" if s > 0 else "mov_sai" if s < 0 else "mov_outro"] += abs(q) if s else q
        d = _d(r.get("Data"))
        if d and s > 0:
            x["d0"] = min(x["d0"] or d, d)
    for r in por["SALDO"]:
        x, d = m(_mat(r, via)), _d(r.get("Data"))
        if d and (x["saldo_data"] is None or d >= x["saldo_data"]):
            x["saldo"], x["saldo_data"] = _f(r.get("Qtde")), d
    for r in por["MINMAX"]:
        x = m(_mat(r, via))
        x["min"], x["max"] = _f(r.get("V1")), _f(r.get("V2"))
    hoje = datetime.now()
    cons_mes: dict[str, dict[str, list]] = defaultdict(dict)
    for r in por["CONSUMO"]:
        nome = _mat(r, "ACO")
        if nome not in M:
            continue        # aço que nunca entrou no estoque (ex.: cordoalha, se não for controlada)
        x, d = M[nome], _d(r.get("Data"))
        v = [_f(r.get("V1")), _f(r.get("V2")), _f(r.get("V3"))]
        cons_mes[nome][r.get("Chave", "")] = v
        if d and x["d0"] and d.date() >= x["d0"].date().replace(day=1):
            x["cons"] = [a + b for a, b in zip(x["cons"], v)]
        if d and d.date() >= (hoje - timedelta(days=31)).date().replace(day=1):
            x["cons30"] = [a + b for a, b in zip(x["cons30"], v)]
    for r in por["VINC"]:
        nome = _mat(r, "ACO")
        if nome in M:
            M[nome]["vinc"] = [a + b for a, b in zip(M[nome]["vinc"], [_f(r.get("V1")), _f(r.get("V2")), _f(r.get("V3"))])]

    def chave(x):
        t = x["aco"]
        g = 0 if t.startswith("CA-50") else 1 if t.startswith("CA-60") else 2 if t.startswith("CA-70") else 3 if t.startswith("CA") else 4
        mb = re.search(r"Ø(\d+),(\d)", t)
        return (g, t.split(" ")[0], float(f"{mb.group(1)}.{mb.group(2)}") if mb else 999)

    itens = []
    for x in sorted(M.values(), key=chave):
        x["mov"] = dict(x["mov"]); x["un"] = sorted(x["un"])
        x["ult_ent"] = x["ult_ent"].strftime("%d/%m/%Y") if x["ult_ent"] else ""
        x["d0"] = x["d0"].strftime("%d/%m/%Y") if x["d0"] else ""
        x["saldo_data"] = x["saldo_data"].strftime("%d/%m/%Y") if x["saldo_data"] else ""
        x["notas"].sort(key=lambda n: datetime.strptime(n["data"], "%d/%m/%Y") if n["data"] else datetime.min, reverse=True)
        x["tipo"] = x["aco"].split(" ")[0]
        itens.append(x)
    tipos = defaultdict(lambda: {"ent": 0.0, "mov_ent": 0.0, "mov_sai": 0.0, "saldo": 0.0, "tem_saldo": False, "cons": [0.0, 0.0, 0.0]})
    for x in itens:
        t = tipos[x["tipo"]]
        t["ent"] += x["ent"]; t["mov_ent"] += x["mov_ent"]; t["mov_sai"] += x["mov_sai"]
        if x["saldo"] is not None:
            t["saldo"] += x["saldo"]; t["tem_saldo"] = True
        t["cons"] = [a + b for a, b in zip(t["cons"], x["cons"])]
    return {"itens": itens, "tipos": dict(tipos), "diag": diag, "cons_mes": {k: dict(v) for k, v in cons_mes.items()}}


def info(db: Session) -> dict | None:
    return json.loads(_cfg(db, "estoque_banco") or "null")
