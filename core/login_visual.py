"""Visual da tela de login: vitrine com os carros produzidos (só apresentação).

As fotos ficam em ``assets/login`` (WebP otimizado) e entram no HTML como
data URI — o Streamlit não serve arquivos locais sem configuração extra.
Carrossel em CSS puro: cada foto aparece por 6 s com fade e um zoom lento
(efeito Ken Burns); a barra de progresso segmentada acompanha a troca.
"""

from __future__ import annotations

import base64
from functools import lru_cache
from pathlib import Path

from core.marca import logo_html

PASTA_FOTOS = Path(__file__).resolve().parent.parent / "assets" / "login"
# (arquivo, nome exibido) — ordem do carrossel.
FOTOS = (
    ("tera.webp", "VW Tera"),
    ("saveiro.webp", "VW Saveiro"),
    ("montana.webp", "Chevrolet Montana"),
    ("tracker.webp", "Chevrolet Tracker"),
)
SEGUNDOS_POR_FOTO = 6

CSS_LOGIN = """
<style>
.qmax-hero { position: relative; height: min(76vh, 700px); min-height: 440px;
  border-radius: 18px; overflow: hidden; border: 1px solid rgba(233, 154, 43, .45);
  box-shadow: 0 24px 60px rgba(0, 0, 0, .35); background: #0c1c2f;
  animation: qmax-sobe .55s ease-out both; }
.qmax-slide { position: absolute; inset: 0; overflow: hidden; opacity: 0;
  animation: qmax-slide var(--qmax-ciclo) linear infinite; will-change: opacity; }
/* o zoom fica só na foto: a etiqueta com o nome do carro não sai do quadro */
.qmax-foto { position: absolute; inset: 0; background-size: cover;
  background-position: center 62%;
  animation: qmax-zoom var(--qmax-ciclo) linear infinite; animation-delay: inherit;
  will-change: transform; }
@keyframes qmax-slide {
  0% { opacity: 0; } 4% { opacity: 1; } 25% { opacity: 1; }
  30% { opacity: 0; } 100% { opacity: 0; } }
@keyframes qmax-zoom {
  0% { transform: scale(1.12); } 30% { transform: scale(1.0); }
  100% { transform: scale(1.0); } }
.qmax-slide .qmax-carro { position: absolute; right: 20px; top: 18px; z-index: 1;
  background: rgba(12, 28, 47, .72); border: 1px solid rgba(233, 154, 43, .55);
  border-radius: 999px; padding: 5px 13px; font-size: 12px; font-weight: 700;
  letter-spacing: .14em; text-transform: uppercase; color: #efefef; }
.qmax-veu { position: absolute; inset: 0; pointer-events: none;
  background: linear-gradient(180deg, rgba(12, 28, 47, 0) 35%, rgba(12, 28, 47, .94) 100%),
              linear-gradient(90deg, rgba(12, 28, 47, .55), rgba(12, 28, 47, 0) 55%); }
.qmax-hero-texto { position: absolute; left: 32px; right: 32px; bottom: 28px; color: #f7f9fc; }
.qmax-kicker { color: #e99a2b; font-size: .8rem; font-weight: 800; letter-spacing: .18em;
  text-transform: uppercase; }
.qmax-hero-texto h1 { font-size: clamp(1.9rem, 3.4vw, 3.1rem); font-weight: 800;
  line-height: 1.05; margin: .45rem 0 .5rem; color: #f7f9fc; padding: 0; }
.qmax-hero-texto p { color: rgba(247, 249, 252, .82); font-size: 1rem; margin: 0 0 16px;
  max-width: 34rem; }
.qmax-prog { display: flex; gap: 6px; max-width: 280px; }
.qmax-prog i { flex: 1; height: 3px; background: rgba(255, 255, 255, .18); border-radius: 2px;
  overflow: hidden; position: relative; }
.qmax-prog i::after { content: ""; position: absolute; inset: 0; background: #e99a2b;
  transform: scaleX(0); transform-origin: left;
  animation: qmax-prog var(--qmax-ciclo) linear infinite;
  animation-delay: inherit; }
@keyframes qmax-prog { 0% { transform: scaleX(0); } 25% { transform: scaleX(1); }
  25.01%, 100% { transform: scaleX(0); } }

.st-key-qmax_login_painel { background: rgba(12, 28, 47, .80);
  border: 1px solid rgba(233, 154, 43, .38); border-radius: 18px; padding: 30px 28px 22px;
  box-shadow: 0 24px 60px rgba(0, 0, 0, .30); backdrop-filter: blur(8px);
  animation: qmax-sobe .55s .12s ease-out both; }
.st-key-qmax_login_painel [data-testid="stForm"] { border: none; padding: 0; }
.qmax-login-marca { margin-bottom: 14px; }
.qmax-login-logo { margin-bottom: 18px; }
.qmax-login-titulo { font-size: 1.45rem; font-weight: 800; color: #f7f9fc; line-height: 1.1;
  padding-top: 14px; border-top: 1px solid rgba(233, 154, 43, .30); }
.qmax-login-sub { color: #9c9c9c; font-size: .92rem; margin: 2px 0 14px; }
@media (max-width: 900px) {
  .qmax-hero { height: 240px; min-height: 240px; }
  .qmax-hero-texto h1 { font-size: 1.5rem; }
  .qmax-hero-texto p { display: none; }
}
@media (prefers-reduced-motion: reduce) {
  .qmax-slide, .qmax-foto { animation: none; } .qmax-slide:first-child { opacity: 1; }
  .qmax-prog { display: none; }
}
</style>
"""

def marca_login() -> str:
    """Logo Versigent + título do sistema no card de login."""
    return (
        "<div class='qmax-login-marca'>"
        f"{logo_html('qmax-login-logo', 34)}"
        "<div class='qmax-login-titulo'>Sistema de Gestão da Qualidade</div></div>"
        "<div class='qmax-login-sub'>Acesso restrito. Entre com sua conta para continuar.</div>"
    )


@lru_cache(maxsize=1)
def _fotos_em_data_uri() -> tuple[tuple[str, str], ...]:
    fotos = []
    for arquivo, nome in FOTOS:
        caminho = PASTA_FOTOS / arquivo
        if caminho.exists():
            dados = base64.b64encode(caminho.read_bytes()).decode("ascii")
            fotos.append((f"data:image/webp;base64,{dados}", nome))
    return tuple(fotos)


@lru_cache(maxsize=1)
def vitrine_html() -> str:
    """Carrossel com as fotos disponíveis (sem fotos: só o fundo da marca)."""
    fotos = _fotos_em_data_uri()
    ciclo = SEGUNDOS_POR_FOTO * max(len(fotos), 1)
    slides = "".join(
        f"<div class='qmax-slide' style='animation-delay:{i * SEGUNDOS_POR_FOTO}s' "
        f"role='img' aria-label='{nome}'>"
        f"<div class='qmax-foto' style=\"background-image:url('{uri}')\"></div>"
        f"<span class='qmax-carro'>{nome}</span></div>"
        for i, (uri, nome) in enumerate(fotos)
    )
    progresso = "".join(
        f"<i style='animation-delay:{i * SEGUNDOS_POR_FOTO}s'></i>" for i in range(len(fotos))
    )
    return (
        f"<div class='qmax-hero' style='--qmax-ciclo:{ciclo}s'>{slides}"
        "<div class='qmax-veu'></div><div class='qmax-hero-texto'>"
        "<div class='qmax-kicker'>Q-MAX · Qualidade</div>"
        "<h1>Qualidade que sai<br>da nossa linha.</h1>"
        "<p>Do posto ao teste, do teste à ação: cada defeito vira aprendizado.</p>"
        f"<div class='qmax-prog'>{progresso}</div></div></div>"
    )


__all__ = ["CSS_LOGIN", "FOTOS", "marca_login", "vitrine_html"]
