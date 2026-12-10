"""Ficha de fabricação da peça: dados do Plannix/Autodoc, programação, itens e embutidos (complementos do cadastro
de produtos do Plannix, editáveis pelo PCP), acabamento, consolo e feedback de tempos e dificuldade."""
import hashlib
import io
import re
from datetime import date, datetime

import pandas as pd
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import autodoc
from . import cadastro as cad
from . import programacao as pg
from .models import ComplementoPeca, FichaFab, ItemProg, Peca
from .status import chave_natural as chave_nat

FAMILIAS = [  # ordem na ficha
    ("Consolo", r"^(CONSOLO|C\d|CT\d)"),
    ("Luva", r"^LUVA"),
    ("Bainha", r"^BAINHA"),
    ("Neoprene / elastômero", r"^(NP|ELAST)"),
    ("Chumbador", r"^(CHUMBADOR|CH\d)"),
    ("Inserto", r"^(INS|INSERT)"),
    ("SPDA / aterramento", r"^(ATERRAMENTO|BANDEIRA)"),
    ("Chapa / cantoneira", r"^(CP|CHAPA|CANTONEIRA)"),
    ("Elétrica", r"^(ELETRODUTO|CAIXA DE PASSAGEM|PVC)"),
    ("Enchimento / EPS", r"^(ENCHIMENTO|EPS)"),
]
ACABAMENTOS = ["Liso de fôrma", "Desempenado", "Alisado", "Ranhurado", "Aparente", "Outro"]
STATUS_ITEM = ["Separado", "Na fôrma", "Falta"]
ARMACAO = "Armação (aço frouxo, kg)"
CONSOLOS = [("C1-N3", "C1 nível 3 · EPS"), ("C1-N6", "C1 nível 6 · luva"), ("C23-N9", "C2/C3 nível 9 · bainha")]
ETAPAS_FB = [("arm", "Armação"), ("forma", "Fôrma"), ("prod", "Produção (concretagem)")]
INFO = {"Sigla", "Nome da Obra", "Etapa", "Peça", "Código", "Produto", "Grupo", "Seção", "Detalhe"}


def chave_tipo(p) -> str:
    """Registro dos itens incluídos que valem para todas as unidades da peça (mesma obra/etapa e mesmo nome)."""
    return f"tipo:{p.obra_id}:{p.peca}"[:60]


def familia(coluna: str) -> str:
    u = coluna.upper().strip()
    return next((f for f, pat in FAMILIAS if re.match(pat, u)), "Outros")


def _nome_col(c: str) -> str:
    return nome_item(re.sub(r"\s*und\d*\s*$", "", str(c)))


# ---------------------------------------------------------------- importação da tabela de complementos

def detectar(conteudo: bytes) -> bool:
    cab = conteudo[:6000].decode("latin-1", "ignore")
    return cab.startswith("Projeto - ") and "\tDetalhe\t" in cab and " und" in cab


def importar(db: Session, conteudo: bytes) -> dict:
    """Relatório de complementos do Plannix (texto com tabulação): guarda, por código, só os itens não zerados.
    Códigos do arquivo que não têm mais nada ficam vazios (o Plannix zerou)."""
    linhas = conteudo.decode("latin-1").replace("\r\n", "\n").split("\n")
    i = next(k for k, l in enumerate(linhas[:10]) if l.startswith("Sigla\t"))
    df = pd.read_csv(io.StringIO("\n".join(linhas[i:])), sep="\t", dtype=str, keep_default_na=False)
    df = df.loc[:, [c for c in df.columns if not str(c).startswith("Unnamed")]]
    df = df[df["Código"].str.strip().str.match(r"^\d+$")]
    cols = [c for c in df.columns if c not in INFO]
    atuais = {c.codigo: c for c in db.scalars(select(ComplementoPeca))}
    n = com = 0
    for r in df.to_dict("records"):
        itens: dict[str, float] = {}
        for c in cols:
            try:
                v = float(str(r[c]).replace(",", ".") or 0)
            except ValueError:
                continue
            if v:
                k = _nome_col(c)
                itens[k] = itens.get(k, 0) + v
        cod = r["Código"].strip()
        x = atuais.get(cod) or ComplementoPeca(codigo=cod)
        x.sigla, x.peca, x.itens, x.atualizado_em = r["Sigla"].strip()[:10], r["Peça"].strip()[:60], itens, datetime.now()
        x.origem = "relatorio"
        if cod not in atuais:
            db.add(x)
        n += 1
        com += 1 if itens else 0
    db.commit()
    return {"linhas": n, "com_itens": com, "colunas": len(cols)}


# ---------------------------------------------------------------- ficha

def _prog(db: Session, codigo: str) -> ItemProg | None:
    rev = pg.revisao_atual(db)
    if not rev:
        return None
    its = list(db.scalars(select(ItemProg).where(ItemProg.revisao_id == rev.id, ItemProg.codigo == codigo).order_by(ItemProg.data)))
    hoje = date.today()
    return next((i for i in its if i.data >= hoje), its[-1] if its else None)


def _f(v):
    try:
        x = float(str(v).replace(",", ".")) if str(v).strip() not in ("", "-") else None
        return x if x else None
    except ValueError:
        return None


def _txt(v) -> str:
    t = str(v if v is not None else "").strip()
    return "" if t in ("-", "None", "nan", "NULL") else t[:60]


def importar_banco(db: Session, conteudo: bytes) -> dict:
    """Complementos lidos direto do banco do Plannix pelo notebook (complementos.sql): uma linha por peça física e
    complemento. Guarda por código os itens (sigla: quantidade), o tipo oficial do Plannix e o detalhe de cada item, e
    os dados da peça (acabamento, concreto, fck de saque, observação). Peça que veio sem complemento fica vazia."""
    texto = conteudo.decode("latin-1")
    df = pd.read_csv(io.StringIO(texto), sep="\t", dtype=str, keep_default_na=False, quoting=3)
    faltam = {"Código", "Complemento", "Quantidade"} - set(df.columns)
    if faltam:
        raise ValueError("Arquivo de complementos sem as colunas: " + ", ".join(sorted(faltam)))
    g: dict = {}
    for r in df.to_dict("records"):
        cod = str(r["Código"]).strip()
        if not re.fullmatch(r"\d+", cod):
            continue
        x = g.setdefault(cod, {"sigla": str(r.get("Sigla Obra", "")).strip()[:10], "peca": str(r.get("Peça", "")).strip()[:60],
                               "itens": {}, "det": {}, "dados": {}})
        for k, campo in (("acabamento", "Acabamento"), ("concreto", "Concreto"), ("obs", "Observação"), ("detalhe", "Detalhe Peça")):
            v = str(r.get(campo, "")).strip()
            if v and v != "-":
                x["dados"][k] = v[:200]
        if _f(r.get("fck Saque")):
            x["dados"]["fck_saque"] = _f(r.get("fck Saque"))
        nome = nome_item(str(r["Complemento"]))
        q = _f(r["Quantidade"])
        if not nome or not q:
            continue
        x["itens"][nome] = round(x["itens"].get(nome, 0) + q, 3)
        dims = [d for d in (_f(r.get("Dim A")), _f(r.get("Dim B")), _f(r.get("Dim C"))) if d]
        x["det"][nome] = {k: v for k, v in {
            "tipo": str(r.get("Tipo", "")).strip(), "un": str(r.get("Unidade", "")).strip(),
            "det": str(r.get("Detalhe", "")).strip(), "mat": str(r.get("Material", "")).strip(),
            "dim": " x ".join(f"{d:g}".replace(".", ",") for d in dims), "peso": _f(r.get("Peso (kg)")),
            # como o Plannix guardou a quantidade: nº de linhas/listas, menor e maior quantidade por lista, unidades da peça
            "linhas": int(_f(r.get("Linhas")) or 0), "listas": int(_f(r.get("Listas")) or 0),
            "qmin": _f(r.get("Qtd mín")), "qmax": _f(r.get("Qtd máx")), "unid": int(_f(r.get("Unidades")) or 0),
            # cadastro do complemento (complementos.sql v3)
            "a": _f(r.get("Dim A")), "b": _f(r.get("Dim B")), "c": _f(r.get("Dim C")),
            "peso_un": _f(r.get("Peso un (kg)")), "vol_un": _f(r.get("Volume un")), "aco_un": _f(r.get("Aço un (kg)")),
            "cod_aux": _txt(r.get("Código auxiliar")), "cod_terc": _txt(r.get("Código terceiro")), "rev": _txt(r.get("Revisão")),
            "etapa": ", ".join(n for n, col in (("armação", "Na armação"), ("concretagem", "Na concretagem"), ("acabamento", "No acabamento"))
                               if _f(r.get(col)))}.items() if v}
    tipos_total = por_unidade(db, g)
    atuais = {c.codigo: c for c in db.scalars(select(ComplementoPeca).where(ComplementoPeca.codigo.in_(list(g) or [""])))}
    agora = datetime.now()
    for cod, x in g.items():
        c = atuais.get(cod) or ComplementoPeca(codigo=cod)
        c.sigla, c.peca, c.itens, c.detalhes, c.dados, c.origem, c.atualizado_em = (
            x["sigla"], x["peca"], x["itens"], x["det"], x["dados"], "banco", agora)
        if cod not in atuais:
            db.add(c)
    db.commit()
    return {"pecas": len(g), "com_itens": sum(1 for x in g.values() if x["itens"]),
            "itens": sum(len(x["itens"]) for x in g.values()), "tipos_total": tipos_total}


def por_unidade(db: Session, g: dict) -> list[str]:
    """O Plannix guarda a quantidade de alguns tipos de complemento como total do tipo de peça (LA de laje, bandeira,
    tubo de içamento...) e de outros por unidade (neoprene, consolo, inserto). O tipo é tratado como "total" quando,
    nas peças com mais de uma unidade, a quantidade dá número inteiro de vezes as unidades em 80% ou mais dos casos
    (mínimo 10 peças). Nesses tipos a ficha mostra quantidade ÷ unidades; se a conta não fecha, fica "conferir"."""
    from collections import defaultdict
    un_app = {}
    if any(not d.get("unid") for x in g.values() for d in x["det"].values()):
        from collections import Counter
        linhas = db.execute(select(Peca.codigo, Peca.obra_id, Peca.peca)).all()
        n = Counter((o, pc) for _, o, pc in linhas)
        un_app = {c: n[(o, pc)] for c, o, pc in linhas}
    for x in g.values():          # idempotente: volta ao número do Plannix antes de decidir de novo
        for nome, d in x["det"].items():
            if "total_tipo" in d:
                x["itens"][nome] = d.pop("total_tipo")
            d.pop("aprox", None), d.pop("conferir", None)
    casos = defaultdict(lambda: [0, 0])
    for cod, x in g.items():
        for nome, d in x["det"].items():
            d.setdefault("unid", un_app.get(cod, 0))
            q, u = x["itens"].get(nome) or 0, d.get("unid") or 0
            if u > 1 and q:
                casos[d.get("tipo", "")][1] += 1
                casos[d.get("tipo", "")][0] += (q / u >= 1 and abs(q / u - round(q / u)) < 1e-6)
    total = sorted(t for t, (k, n) in casos.items() if t and n >= 10 and k / n >= 0.8)
    for x in g.values():
        for nome, d in x["det"].items():
            q, u = x["itens"].get(nome) or 0, d.get("unid") or 0
            if d.get("tipo") not in total or u <= 1 or not q:
                continue
            r = q / u
            d["total_tipo"] = q
            if abs(r - round(r)) < 1e-6:
                x["itens"][nome] = round(r)
            elif round(r) >= 1 and abs(r - round(r)) <= 0.15:      # unidade cancelada depois da lista: arredonda e avisa
                x["itens"][nome] = round(r)
                d["aprox"] = True
            else:
                x["itens"][nome] = None
                d["conferir"] = True
    return total


# tipo do complemento no Plannix (PJTIPOCOMPLEMENTO) -> família na ficha
FAM_PLANNIX = {
    "consolo": "Consolo", "luva": "Luva", "bainha": "Bainha", "neoprene": "Neoprene / elastômero",
    "inserto": "Inserto", "insert": "Inserto", "inserto de emenda": "Inserto de emenda",
    "spda": "SPDA / aterramento", "aterrinser": "SPDA / aterramento", "bandeira": "SPDA / aterramento",
    "tubo-içamento": "Içamento", "tubo-icamento": "Içamento", "enchimento": "Enchimento / EPS",
    "generico": "Genérico", "genérico": "Genérico",
}


AMPLOS = {"generico", "genérico", "inserto", "insert"}   # no Plannix juntam chumbador, chapa, cantoneira, rótula...


def nome_item(nome: str) -> str:
    """Mesmo item vindo do relatório (cp1252) ou do banco: aspas curvas viram aspas retas, sem espaço sobrando."""
    for a in ("\x93", "\x94", "\u201c", "\u201d", "\u2033"):
        nome = nome.replace(a, '"')
    return re.sub(r"\s+", " ", nome).strip()


def familia_do_item(nome: str, det: dict | None) -> str:
    """Família pelo tipo oficial do Plannix (PJTIPOCOMPLEMENTO); sem ele, pelo começo do nome."""
    t = ((det or {}).get("tipo") or "").strip()
    if t.lower() in FAM_PLANNIX and t.lower() not in AMPLOS:
        return FAM_PLANNIX[t.lower()]
    pelo_nome = familia(nome)          # tipo amplo (inserto, genérico) ou sem nome conhecido: o nome separa chumbador, chapa...
    if pelo_nome != "Outros" or not t:
        return pelo_nome
    return FAM_PLANNIX.get(t.lower(), t if len(t) <= 3 else t[:1].upper() + t[1:].lower())


def descricao_item(det: dict | None) -> str:
    d = det or {}
    partes = [f"det. {d['det']}" if d.get("det") else "", d.get("mat", ""), d.get("dim", ""),
              f"{d['peso']:.2f} kg".replace(".", ",") if d.get("peso") else ""]
    if d.get("total_tipo"):
        t = f"{d['total_tipo']:g}".replace(".", ",")
        partes.append(f"Plannix: {t} para as {d.get('unid')} unidades do tipo, conferir no projeto" if d.get("conferir") else
                      f"Plannix: {t} para as {d.get('unid')} unidades do tipo{' (conta não fecha exata, conferir)' if d.get('aprox') else ''}")
    return " · ".join(x for x in partes if x)


def reaplicar_por_unidade(db: Session) -> list[str] | None:
    """Aplica a regra de quantidade por unidade nos complementos já gravados (sem esperar o notebook mandar de novo)."""
    import json as _json
    from .models import Config
    cs = list(db.scalars(select(ComplementoPeca).where(ComplementoPeca.origem == "banco")))
    if not cs:
        return None
    g = {c.codigo: {"itens": dict(c.itens or {}), "det": {k: dict(v or {}) for k, v in (c.detalhes or {}).items()}} for c in cs}
    total = por_unidade(db, g)
    for c in cs:
        c.itens, c.detalhes = g[c.codigo]["itens"], g[c.codigo]["det"]
    cfg = db.get(Config, "complementos_banco")
    if cfg and cfg.valor:
        v = _json.loads(cfg.valor)
        v["tipos_total"] = total
        cfg.valor = _json.dumps(v)
    db.commit()
    return total


def resumo_tipos(db: Session) -> list[dict]:
    """Por tipo de complemento do Plannix: em quantas peças aparece, quais itens, em que produtos (pilar, viga, laje...)
    e se a quantidade vem por unidade ou como total do tipo de peça."""
    from collections import Counter, defaultdict
    import json as _json
    from .models import Config
    cfg = db.get(Config, "complementos_banco")
    total = set((_json.loads(cfg.valor).get("tipos_total") or []) if cfg and cfg.valor else [])
    prod = dict(db.execute(select(Peca.codigo, Peca.produto)).all())
    pecas, itens, produtos, ex, conf = Counter(), defaultdict(Counter), defaultdict(Counter), {}, Counter()
    pares = defaultdict(Counter)   # (unidades, quantidade do Plannix): mostra se a quantidade cresce com as unidades
    for c in db.scalars(select(ComplementoPeca).where(ComplementoPeca.origem == "banco")):
        vistos = set()
        for nome, det in (c.detalhes or {}).items():
            t = ((det or {}).get("tipo") or "(sem tipo)").strip()
            itens[t][nome] += 1
            conf[t] += bool((det or {}).get("conferir") or (det or {}).get("aprox"))
            u = (det or {}).get("unid") or 0
            if u > 1:
                pares[t][(u, (det or {}).get("total_tipo") or (c.itens or {}).get(nome))] += 1
            ex.setdefault((t, nome), (c.codigo, f"{c.sigla} {c.peca}".strip(), (c.itens or {}).get(nome), (det or {}).get("un", ""), descricao_item(det)))
            if t not in vistos:
                vistos.add(t)
                pecas[t] += 1
                produtos[t][(prod.get(c.codigo) or "?").strip().upper()] += 1
    return [{"tipo": t, "familia": familia_do_item("", {"tipo": t}) if t != "(sem tipo)" else "", "pecas": n,
             "n_itens": len(itens[t]), "itens": itens[t].most_common(12), "produtos": produtos[t].most_common(5),
             "ex": ex.get((t, itens[t].most_common(1)[0][0])), "total": t in total, "conferir": conf[t],
             "pares": " ".join(f"{u}u:{q:g}x{n}" for (u, q), n in sorted(pares[t].items(), key=lambda kv: -kv[1])[:25])}
            for t, n in pecas.most_common()]


def grupos_da_peca(db: Session, p: Peca, c, d: dict | None = None, comp=None, com_armacao: bool = True, tipo_f=False) -> list:
    """Materiais de uma unidade, como na ficha: complementos do Plannix (por unidade), itens a mais, ajustes do PCP e
    a armação. Cada item: chave, nome, un, desc, plannix, usar, efetivo (o que vale), incluido."""
    if d is None:
        f = db.get(FichaFab, p.codigo)
        d = dict(f.dados) if f else {}
    if comp is None:
        comp = db.get(ComplementoPeca, p.codigo)
    plannix = dict(comp.itens) if comp else {}
    dets = dict(comp.detalhes or {}) if comp else {}
    salvo = d.get("itens", {})
    if plannix:   # o que foi salvo com o nome do relatório continua valendo quando o item passa a vir do banco
        por_norma = {nome_item(k).upper(): k for k in plannix}
        salvo = {por_norma.get(nome_item(k).upper(), k) if k != ARMACAO else k: v for k, v in salvo.items()}
    if tipo_f is False:
        tipo_f = db.get(FichaFab, chave_tipo(p))
    extras = {**{k: {**v, "escopo": "todas"} for k, v in ((tipo_f.dados or {}).get("extras", {}) if tipo_f else {}).items()},
              **{k: {**v, "escopo": "unidade"} for k, v in d.get("extras", {}).items()}}
    grupos: dict[str, list] = {}
    aco = p.peso_aco_frouxo or (c.aco_passivo if c and c.aco_passivo else None)
    vazio = {"usar": None, "local": "", "status": "", "incluido": None}
    if com_armacao:
        from .aco import resumo_ficha
        from .models import AcoPeca
        ap = db.get(AcoPeca, p.codigo)
        grupos.setdefault("Armação", []).append({"chave": ARMACAO, "nome": "Armadura", "plannix": round(aco, 1) if aco else None,
                                                 "un": "kg", "desc": resumo_ficha(ap.itens) if ap else "", **vazio, **salvo.get(ARMACAO, {})})
    antigos = {k for k in salvo if k != ARMACAO and k not in plannix and k not in extras}   # incluídos na versão anterior
    for nome in sorted(set(plannix) | set(extras) | antigos, key=lambda k: (familia_do_item(k, dets.get(k)), chave_nat(k))):
        ex = extras.get(nome)
        fam = (ex or {}).get("familia") or familia_do_item(nome, dets.get(nome))
        x = {"chave": nome, "nome": nome, "plannix": plannix.get(nome), "un": (dets.get(nome) or {}).get("un", ""),
             "desc": descricao_item(dets.get(nome)), **vazio, **salvo.get(nome, {})}
        if ex:
            x["incluido"] = ex
            if ex.get("onde"):
                x["desc"] = " · ".join(v for v in (f"Onde: {ex['onde']}", x["desc"]) if v)
            if x["usar"] is None:
                x["usar"] = ex.get("qtd")
        elif nome in antigos:
            x["incluido"] = {"escopo": "unidade", "quem": "", "quando": ""}
        grupos.setdefault(fam, []).append(x)
    ordem = ["Armação"] + [fm for fm, _ in FAMILIAS] + sorted(k for k in grupos if k not in {fm for fm, _ in FAMILIAS} | {"Armação", "Outros"}) + ["Outros"]
    grupos_l = []
    for fm in ordem:
        if fm not in grupos:
            continue
        its = grupos[fm]
        for x in its:
            x["efetivo"] = x["usar"] if x["usar"] is not None else x["plannix"]
        un = sum(x["efetivo"] or 0 for x in its) if fm != "Armação" else None
        grupos_l.append((fm, its, un))
    return grupos_l


def montar(db: Session, codigo: str) -> dict | None:
    p = db.scalar(select(Peca).where(Peca.codigo == codigo))
    if not p:
        return None
    f = db.get(FichaFab, codigo)
    d = dict(f.dados) if f else {}
    c = cad.de_peca(cad.indice(db), p)
    ad = autodoc.de(autodoc.indice(db), p.obra_id, p.peca)
    it = _prog(db, codigo)
    comp = db.get(ComplementoPeca, codigo)
    dets = dict(comp.detalhes or {}) if comp else {}
    dados_px = dict(comp.dados or {}) if comp else {}
    grupos_l = grupos_da_peca(db, p, c, d, comp)
    nao_leva = [] if any(dets.values()) else [fm for fm, _ in FAMILIAS if fm not in {g[0] for g in grupos_l}]
    n_itens = sum(len(its) for _, its, _ in grupos_l)
    unidades = list(db.scalars(select(Peca).where(Peca.obra_id == p.obra_id, Peca.peca == p.peca).order_by(Peca.codigo)))
    prot = "Não"
    if p.modelo_protensao or (c and c.cordoalhas):
        prot = " · ".join(x for x in [p.modelo_protensao,
                                      f"{c.cordoalhas} cordoalhas Ø{c.cord_diam}" if c and c.cordoalhas else ""] if x)
    info = [x for x in [dados_px.get("obs", ""), dados_px.get("detalhe", ""),
                        ad.observacoes if ad and ad.observacoes else "", it.obs if it and it.obs else "",
                        c.etapa2_obs if c and c.etapa2_obs else ""] if x]
    cons_padrao = "2" if (c and c.etapa2 == "sim") else ("1" if c and c.etapa2 == "nao" else "")
    return {
        "p": p, "f": f, "d": d, "c": c, "ad": ad, "it": it, "grupos": grupos_l, "unidades": unidades,
        "n_itens": n_itens, "nao_leva": nao_leva, "FAMILIAS_TODAS": [fm for fm, _ in FAMILIAS] + ["Outros"],
        "pos": next((k + 1 for k, u in enumerate(unidades) if u.codigo == p.codigo), 1),
        "prot": prot, "info": " · ".join(info), "cons_padrao": cons_padrao, "tem_complemento": comp is not None,
        "comp": comp, "px": dados_px,
        "acab_plannix": next((a for a in ACABAMENTOS if dados_px.get("acabamento", "").strip().lower() == a.lower()), ""),
        "nave": d.get("nave") or (it.nave if it else ""), "forma": d.get("forma") or (it.forma if it else ""),
        "data": d.get("data") or (it.data.strftime("%d/%m/%Y") if it else ""),
        "ACABAMENTOS": ACABAMENTOS, "STATUS_ITEM": STATUS_ITEM, "CONSOLOS": CONSOLOS, "ETAPAS_FB": ETAPAS_FB,
    }


def _num(v):
    try:
        return float(str(v).replace(",", ".")) if str(v).strip() != "" else None
    except ValueError:
        return None


def ancora(nome: str) -> str:
    return "it-" + hashlib.md5(nome.encode("utf-8")).hexdigest()[:10]


def salvar(db: Session, codigo: str, form, quem: str, pode_qtd: bool, pode_incluir: bool = False) -> FichaFab:
    """Grava o formulário. A quantidade "usar" só muda para PCP/administrador; toda mudança de quantidade fica no
    histórico com o valor anterior."""
    f = db.get(FichaFab, codigo) or FichaFab(codigo=codigo, dados={}, alteracoes=[])
    if f not in db:
        db.add(f)
    d = dict(f.dados or {})
    alt = list(f.alteracoes or [])
    from .plannix import BAHIA
    agora = datetime.now(BAHIA).strftime("%d/%m/%Y %H:%M")
    for k in ("nave", "forma", "data", "acabamento", "acab_obs", "cons_metodo", "cons_tipo", "obs"):
        d[k] = (form.get(k) or "").strip()[:300]
    itens = dict(d.get("itens", {}))
    comp = db.get(ComplementoPeca, codigo)
    base = dict(comp.itens) if comp else {}
    p = db.scalar(select(Peca).where(Peca.codigo == codigo))
    if p and p.peso_aco_frouxo:
        base[ARMACAO] = round(p.peso_aco_frouxo, 1)
    t0 = db.get(FichaFab, chave_tipo(p)) if p else None
    for k, v in {**((t0.dados or {}).get("extras", {}) if t0 else {}), **d.get("extras", {})}.items():
        base.setdefault(k, v.get("qtd"))
    extras_atuais = set(((t0.dados or {}).get("extras", {}) if t0 else {})) | set(d.get("extras", {}))
    incluido = None
    for chave in form.getlist("item"):
        x = dict(itens.get(chave, {}))
        x["local"] = (form.get(f"local::{chave}") or "").strip()[:80]
        st = (form.get(f"status::{chave}") or "").strip()
        x["status"] = st if st in STATUS_ITEM else ""
        if pode_qtd or (pode_incluir and chave in extras_atuais):   # item a mais: quem incluiu também acerta a quantidade
            novo = _num(form.get(f"usar::{chave}"))
            efetivo = x.get("usar") if x.get("usar") is not None else base.get(chave)
            if novo != efetivo:   # só o que o PCP mudou de fato; o resto continua seguindo o Plannix
                alt.append({"quando": agora, "quem": quem, "campo": chave, "de": efetivo, "para": novo})
                x["usar"] = novo
        itens[chave] = x
    nova = (form.get("novo_item") or "").strip()[:60]
    if nova and (pode_qtd or pode_incluir) and p:
        fam = form.get("novo_familia") or "Outros"
        ex = {"familia": fam if fam in [f for f, _ in FAMILIAS] + ["Outros"] else "Outros", "qtd": _num(form.get("novo_qtd")),
              "onde": (form.get("novo_onde") or "").strip()[:80], "quem": quem, "quando": agora}
        if form.get("novo_escopo") == "todas":
            t = db.get(FichaFab, chave_tipo(p)) or FichaFab(codigo=chave_tipo(p), dados={}, alteracoes=[])
            if t not in db:
                db.add(t)
            td = dict(t.dados or {})
            td["extras"] = {**td.get("extras", {}), nova: ex}
            t.dados, t.atualizado_em, t.atualizado_por = td, datetime.now(), quem
        else:
            d["extras"] = {**d.get("extras", {}), nova: ex}
        alt.append({"quando": agora, "quem": quem, "campo": f"incluído: {nova}", "de": None, "para": ex["qtd"]})
        incluido = (nova, ex["familia"], "todas" if form.get("novo_escopo") == "todas" else "unidade")
    rem = form.get("remover") or ""
    if rem and (pode_qtd or pode_incluir) and p and "::" in rem:
        escopo, chave = rem.split("::", 1)
        if escopo == "todas" and (t := db.get(FichaFab, chave_tipo(p))):
            td = dict(t.dados or {})
            td["extras"] = {k: v for k, v in td.get("extras", {}).items() if k != chave}
            t.dados = td
        else:
            d["extras"] = {k: v for k, v in d.get("extras", {}).items() if k != chave}
        itens.pop(chave, None)
        alt.append({"quando": agora, "quem": quem, "campo": f"removido: {chave}", "de": None, "para": None})
    d["itens"] = itens
    fb = {}
    for k, _ in ETAPAS_FB:
        dif = _num(form.get(f"fb_dif_{k}"))
        fb[k] = {"esp": _num(form.get(f"fb_esp_{k}")), "real": _num(form.get(f"fb_real_{k}")),
                 "dif": int(dif) if dif and 1 <= dif <= 5 else None, "obs": (form.get(f"fb_obs_{k}") or "").strip()[:200]}
    d["fb"] = fb
    f.dados, f.alteracoes, f.atualizado_em, f.atualizado_por = d, alt[-200:], datetime.now(), quem
    db.commit()
    f.incluido_agora = incluido
    return f
