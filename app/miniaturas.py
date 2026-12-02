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
LARGURA = {"m": 520, "g": 2600}
QUALIDADE = {"m": 62, "g": 72}
_sem = threading.Semaphore(2)


def _nome(rel: str, t: str) -> str:
    return re.sub(r"[^\w.-]+", "_", rel)[-150:] + f"__{t}.webp"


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
            larg = max(pg.rect.width, 1)
            z = min(LARGURA[t] * 1.15 / larg, 6.0)      # um pouco a mais: a margem branca sai no corte
            pix = pg.get_pixmap(matrix=pymupdf.Matrix(z, z), alpha=False)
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
