"""Miniaturas do desenho da peça (prancha lida ou PDF do Autodoc já guardado no servidor).

Geradas na hora em que alguém abre, uma vez só, e guardadas em disco: "m" (card, ~520 px) e "g" (ampliada, ~2600 px),
em WEBP, sem a margem branca. Duas gerações por vez no máximo, para não pesar no servidor. Somem quando o PDF de
origem sai (peça toda fabricada, ver autodoc.limpar_arquivos).
"""
from __future__ import annotations

import re
import threading
from pathlib import Path

from .db import DATA_DIR

DIR = DATA_DIR / "miniaturas"
LARGURA = {"m": 520, "g": 2600, "p": 560}
QUALIDADE = {"m": 62, "g": 72, "p": 70}
VERSAO_RECORTE = "3"    # muda quando a regra do recorte muda: as miniaturas da peça são refeitas

# títulos das vistas na prancha, na ordem de preferência para mostrar a peça
_VISTAS = [r"VISTA\s+LATERAL", r"VISTA\s+FRONTAL", r"ELEVA[CÇ][AÃ]O", r"VISTA\s+[A-Z]\b", r"FORMA\b(?!.*ARMA)", r"FACE\s+[A-Z1-9]",
           r"VISTA\s+SUPERIOR", r"PLANTA\b(?!.*LOCA)", r"VISTA\b"]
_TITULO = re.compile(r"^(VISTA|CORTE|DETALHE|ELEVA|PLANTA|FORMA|F[OÔ]RMA|GABARITO|TABELA|RESUMO|SOLDA|CONSOLO|ARMA|SE[CÇ][AÃ]O|FACE|"
                     r"ESQUEMA|POSI[CÇ][AÃ]O|LISTA|QUADRO|NOTAS?|LEGENDA|ELAST|NEOPRENE|INSERT|ALÇA|AL[CÇ]A)", re.I)
_sem = threading.Semaphore(2)


def _nome(rel: str, t: str) -> str:
    return re.sub(r"[^\w.-]+", "_", rel)[-150:] + f"__{t}{VERSAO_RECORTE if t == 'p' else ''}.webp"


def recorte(pg) -> "object | None":
    """Retângulo da vista principal da peça na prancha (vista lateral/frontal/elevação...), pelo título da vista:
    vai do título até o próximo título abaixo na mesma coluna, e até o próximo título à direita. None: não achou."""
    import pymupdf
    spans = []
    for b in pg.get_text("dict")["blocks"]:
        for ln in b.get("lines", []):
            t = " ".join(s_["text"] for s_ in ln["spans"]).strip()
            if t:
                spans.append((t.upper(), pymupdf.Rect(ln["bbox"])))
    tits = [(t, r) for t, r in spans if _TITULO.match(t) and len(t) <= 60]
    if not tits:
        return None
    esc = None
    for pad in _VISTAS:
        cand = [(t, r) for t, r in tits if re.match(pad, t)]
        if cand:
            esc = min(cand, key=lambda x: (x[1].y0, x[1].x0))
            break
    if not esc:
        return None
    W, H = pg.rect.width, pg.rect.height
    h = esc[1]
    y0 = h.y1 + 1
    abaixo = [r.y0 for t, r in tits if r.y0 > h.y1 + 2 and abs(r.x0 - h.x0) < 0.12 * W]
    y1 = min(abaixo) - 2 if abaixo else H * 0.97
    direita = [r.x0 for t, r in tits if r.x0 > h.x0 + 0.06 * W and r.y0 < y1]
    x1 = min(direita) - 4 if direita else W * 0.98
    x0 = max(0, h.x0 - 0.02 * W)
    clip = pymupdf.Rect(x0, y0, x1, y1) & pg.rect
    if clip.width < 0.04 * W or clip.height < 0.02 * H:
        return None
    return clip


def gerar(rel: str, t: str = "m") -> Path | None:
    """Caminho da miniatura do PDF (relativo a DATA_DIR); cria se ainda não existe ou se o PDF mudou."""
    import pymupdf
    from PIL import Image, ImageOps
    t = t if t in LARGURA else "m"
    pdf = DATA_DIR / rel
    if not rel or not pdf.exists():
        return None
    DIR.mkdir(parents=True, exist_ok=True)
    out = DIR / _nome(rel, t)
    if out.exists() and out.stat().st_mtime >= pdf.stat().st_mtime:
        return out
    with _sem:
        if out.exists() and out.stat().st_mtime >= pdf.stat().st_mtime:
            return out
        with pymupdf.open(pdf) as doc:
            pg = doc[0]
            clip = None
            if t == "p":
                try:
                    clip = recorte(pg)
                except Exception:   # noqa: BLE001  prancha estranha: fica a folha inteira
                    clip = None
            area = clip or pg.rect
            larg = max(area.width, 1)
            z = min(LARGURA[t] * 1.15 / larg, 12.0)     # um pouco a mais: a margem branca sai no corte
            pix = pg.get_pixmap(matrix=pymupdf.Matrix(z, z), alpha=False, clip=clip)
            img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
        caixa = ImageOps.invert(img.convert("L")).point(lambda v: 255 if v > 24 else 0).getbbox()
        if caixa:
            m = 6
            img = img.crop((max(0, caixa[0] - m), max(0, caixa[1] - m), min(img.width, caixa[2] + m), min(img.height, caixa[3] + m)))
        if img.width > LARGURA[t]:
            img = img.resize((LARGURA[t], max(1, round(img.height * LARGURA[t] / img.width))), Image.LANCZOS)
        tmp = out.with_suffix(".tmp")
        img.save(tmp, "WEBP", quality=QUALIDADE[t], method=4)
        tmp.replace(out)
    return out


def limpar(manter: set[str]) -> int:
    """Apaga miniaturas de PDFs que não estão mais guardados. Devolve bytes liberados."""
    if not DIR.exists():
        return 0
    vivos = {_nome(r, t) for r in manter for t in LARGURA}
    livres = 0
    for p in DIR.iterdir():
        if p.is_file() and p.name not in vivos:
            livres += p.stat().st_size
            p.unlink()
    return livres
