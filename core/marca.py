"""Identidade visual Versigent: logo (SVG branco do template oficial).

O Streamlit não serve arquivos locais sem configuração extra, então o logo
entra no HTML como data URI.
"""

from __future__ import annotations

import base64
from functools import lru_cache
from pathlib import Path

ARQUIVO_LOGO = Path(__file__).resolve().parent.parent / "assets" / "marca" / "versigent_branco.svg"


@lru_cache(maxsize=1)
def logo_data_uri() -> str:
    """Data URI do logo branco; vazio se o arquivo não existir."""
    if not ARQUIVO_LOGO.exists():
        return ""
    dados = base64.b64encode(ARQUIVO_LOGO.read_bytes()).decode("ascii")
    return f"data:image/svg+xml;base64,{dados}"


def logo_html(classe: str, altura_px: int) -> str:
    """``<img>`` do logo com texto alternativo; vazio sem o arquivo."""
    uri = logo_data_uri()
    if not uri:
        return ""
    return (
        f"<img class='{classe}' src='{uri}' alt='Versigent' "
        f"style='height:{altura_px}px;width:auto;display:block'>"
    )


def css_logo_cabecalho() -> str:
    """Logo pequeno à direita do cabeçalho azul (``.header-blue``) de cada tela."""
    uri = logo_data_uri()
    if not uri:
        return ""
    return (
        "<style>.header-blue { position: relative; padding-right: 130px !important; }"
        ".header-blue::after { content: ''; position: absolute; right: 14px; top: 50%;"
        " width: 96px; height: 20px; transform: translateY(-50%); opacity: .92;"
        f" background: url('{uri}') no-repeat right center / contain; }}"
        "@media (max-width: 640px) { .header-blue { padding-right: 14px !important; }"
        " .header-blue::after { display: none; } }</style>"
    )


__all__ = ["css_logo_cabecalho", "logo_data_uri", "logo_html"]
