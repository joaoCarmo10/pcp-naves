"""Subforma do Plannix para cada fôrma do app, para a planilha de integração (upload) da programação no Plannix.

O app chama as fôrmas como a fábrica ('N1 - F7 Piauí 40x60'); o Plannix programa por SUBFORMA ('FA-40X40A').
A ligação é aprendida do histórico: a peça que o app programou numa fôrma e que depois teve bip de fôrma ou
concretagem no Plannix numa subforma. O PCP pode fixar a subforma de cada fôrma (e, quando a fôrma tem mais de uma,
por seção). Ordem de escolha para uma peça: fixada por fôrma+seção, fixada por fôrma, aprendida por fôrma+seção,
aprendida por fôrma."""
from __future__ import annotations

import json
import re
from collections import Counter, defaultdict

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import formas as fm
from .models import Config, EtapaBip, Forma, ItemProg, Peca, RevisaoProg

CHAVE = "subformas_plannix"
ETAPAS_FORMA = ("FORMA", "FORMAARMACAO", "CONCRETAGEM")


def _sec(s: str) -> str:
    return re.sub(r"\s+", "", (s or "").upper()).replace(",", ".")


def fixadas(db: Session) -> dict[str, str]:
    """{'<forma codigo>': 'SUBFORMA', '<forma codigo>|<seção>': 'SUBFORMA'} gravado pelo PCP."""
    c = db.get(Config, CHAVE)
    try:
        return json.loads(c.valor) if c and c.valor else {}
    except ValueError:
        return {}


def gravar(db: Session, mapa: dict[str, str]) -> None:
    c = db.get(Config, CHAVE) or Config(chave=CHAVE)
    c.valor = json.dumps({k: v.strip().upper() for k, v in mapa.items() if v and v.strip()}, ensure_ascii=False)
    db.add(c)


def importar(db: Session, conteudo: bytes) -> dict:
    """subformas.sql: catálogo (CAT) e programação do Plannix por peça (PROG)."""
    import io
    import pandas as pd
    df = pd.read_csv(io.StringIO(conteudo.decode("latin-1")), sep="\t", dtype=str, keep_default_na=False, quoting=3)
    if "Fonte" not in df.columns or "Subforma" not in df.columns:
        raise ValueError("Arquivo de subformas sem as colunas Fonte e Subforma.")
    cat, prog = [], {}
    for r in df.to_dict("records"):
        nome = str(r.get("Subforma", "")).strip().upper()
        if not nome:
            continue
        if r["Fonte"] == "CAT":
            cat.append({"nome": nome, "forma": str(r.get("Forma", "")).strip(), "secao": str(r.get("Seção", "")).strip(),
                        "comp": str(r.get("Comprimento", "")).strip(), "off": str(r.get("Desativada", "0")).strip() in ("1", "1.0")})
        elif r["Fonte"] == "PROG" and str(r.get("Código", "")).strip():
            prog[str(r["Código"]).strip()] = nome          # ordenado por data: fica a última
    c = db.get(Config, "subformas_plannix_cat") or Config(chave="subformas_plannix_cat")
    c.valor = json.dumps({"cat": cat, "prog": prog}, ensure_ascii=False)
    db.add(c)
    return {"linhas": len(df), "catalogo": len(cat), "programadas": len(prog)}


def catalogo(db: Session) -> dict:
    c = db.get(Config, "subformas_plannix_cat")
    try:
        return json.loads(c.valor) if c and c.valor else {"cat": [], "prog": {}}
    except ValueError:
        return {"cat": [], "prog": {}}


def aprendidas(db: Session) -> dict:
    """Contagem fôrma do app -> subforma do Plannix: pela programação do Plannix (subformas.sql) quando houver;
    senão pelo bip de fôrma ou concretagem. A mesma peça, programada no app numa fôrma e no Plannix numa subforma."""
    cat = catalogo(db)
    sub: dict[str, str] = {}
    for cod, nome in db.execute(select(EtapaBip.codigo, EtapaBip.forma).where(EtapaBip.etapa.in_(ETAPAS_FORMA), EtapaBip.forma != "")
                                .order_by(EtapaBip.quando)):
        sub[cod] = nome.strip().upper()
    sub.update(cat.get("prog") or {})       # a programação do Plannix vale mais que o bip
    formas = list(db.scalars(select(Forma)))
    cache: dict[str, str | None] = {}

    def forma_de(txt: str) -> str | None:
        if txt not in cache:
            f = next((f for f in formas if txt and fm.item_e_da_forma(txt, f)), None)
            cache[txt] = f.codigo if f else None
        return cache[txt]

    oficiais = [r.id for r in db.scalars(select(RevisaoProg).where(RevisaoProg.rascunho.is_not(True)))]
    prog: dict[str, str] = {}
    for cod, txt in db.execute(select(ItemProg.codigo, ItemProg.forma).where(ItemProg.revisao_id.in_(oficiais or [0]),
                                                                            ItemProg.codigo.in_(list(sub) or [""]))
                               .order_by(ItemProg.data)):
        if cod and txt:
            prog[cod] = txt
    secao = dict(db.execute(select(Peca.codigo, Peca.secao).where(Peca.codigo.in_(list(prog) or [""]))).all())
    por_forma: dict[str, Counter] = defaultdict(Counter)
    por_secao: dict[str, Counter] = defaultdict(Counter)
    for cod, txt in prog.items():
        fc = forma_de(txt)
        if not fc:
            continue
        por_forma[fc][sub[cod]] += 1
        por_secao[f"{fc}|{_sec(secao.get(cod, ''))}"][sub[cod]] += 1
    ativas = [x["nome"] for x in cat.get("cat") or [] if not x.get("off")]
    return {"forma": por_forma, "secao": por_secao, "todas": sorted(set(ativas) or set(sub.values())),
            "info": {x["nome"]: x for x in cat.get("cat") or []}}


class Resolvedor:
    """Escolhe a subforma de cada item de programação; guarda de onde veio para a planilha avisar."""

    def __init__(self, db: Session):
        self.fix = fixadas(db)
        self.apr = aprendidas(db)
        self.formas = list(db.scalars(select(Forma)))
        self._f: dict[str, Forma | None] = {}

    def forma(self, txt: str) -> Forma | None:
        if txt not in self._f:
            self._f[txt] = next((f for f in self.formas if txt and fm.item_e_da_forma(txt, f)), None)
        return self._f[txt]

    def de(self, forma_txt: str, secao: str) -> tuple[str, str]:
        """(subforma, origem): origem = 'fixada', 'histórico' ou '' (sem subforma)."""
        f = self.forma(forma_txt)
        if not f:
            return "", ""
        ks = f"{f.codigo}|{_sec(secao)}"
        if self.fix.get(ks):
            return self.fix[ks], "fixada"
        if self.fix.get(f.codigo):
            return self.fix[f.codigo], "fixada"
        for c in (self.apr["secao"].get(ks), self.apr["forma"].get(f.codigo)):
            if c:
                return c.most_common(1)[0][0], "histórico"
        return "", ""


def tabela(db: Session) -> list[dict]:
    """Uma linha por fôrma do app para a tela de subformas: fixada, aprendida e as seções que a fôrma já teve."""
    fix, apr = fixadas(db), aprendidas(db)
    out = []
    ult: dict[str, Forma] = {}
    for f in db.scalars(select(Forma).where(Forma.situacao != "desativada").order_by(Forma.id)):
        ult[f.codigo] = f        # uma linha por fôrma (a versão mais nova)
    for f in sorted(ult.values(), key=lambda f: (f.nave, f.nome)):
        sug = apr["forma"].get(f.codigo, Counter()).most_common(4)
        secs = sorted((k.split("|", 1)[1], c.most_common(1)[0]) for k, c in apr["secao"].items() if k.startswith(f.codigo + "|"))
        out.append({"f": f, "fixada": fix.get(f.codigo, ""), "sug": sug, "secoes": [s for s in secs if s[0]],
                    "fix_sec": {k.split("|", 1)[1]: v for k, v in fix.items() if k.startswith(f.codigo + "|")}})
    return out
