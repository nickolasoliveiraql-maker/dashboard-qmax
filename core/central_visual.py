"""Central de ferramentas em linha do tempo (só apresentação).

Inspirada no slide de linha do tempo do template Versigent: os módulos são as
etapas do fluxo da qualidade — Detectar → Tratar → Agir → Medir → Custear —,
como círculos numerados numa linha dourada, com o card alternando acima e
abaixo. Cadastros Mestres e Administração ficam numa faixa de base.

As funções ``*_html`` são puras (testáveis); ``render_central`` monta a tela.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from html import escape
from typing import Callable

import streamlit as st

from core.marca import logo_html
from core.ui_kit import icone_html


@dataclass(frozen=True)
class Etapa:
    numero: int
    verbo: str
    titulo: str
    icone: str
    destino: str
    descricao: str


@dataclass(frozen=True)
class Indicador:
    """Número principal do card e um alerta opcional (``alerta`` > 0 acende)."""

    valor: int | None
    rotulo: str
    alerta: int | None = None
    rotulo_alerta: str = ""


ETAPAS = (
    Etapa(1, "Detectar", "FTQ — First Time Quality", "search", "FTQ",
          "Defeitos do teste elétrico: Pareto, engenharia do chicote e surtos."),
    Etapa(2, "Tratar", "Confiabilidade", "factory", "Gestão de CN's",
          "CNs, etapas, prazos e capacidade semanal da equipe."),
    Etapa(3, "Agir", "Conectados com a qualidade", "task_alt", "Cartões Q-MAX",
          "Cartões Q-MAX: painel, ações, cobranças e metas."),
    Etapa(4, "Medir", "Calibração", "straighten", "Gestão de Calibração",
          "Equipamentos, vencimentos e análise de certificados."),
    Etapa(5, "Custear", "Custos da não Qualidade", "payments", "Custos da não Qualidade",
          "Garantia, chargeback e contenção por cliente, e as etapas da DPE."),
)
BASE = (
    Etapa(0, "Base", "Cadastros Mestres", "folder_open", "Cadastros Mestres",
          "Clientes, projetos, part numbers, linhas, postos, turnos e defeitos."),
    Etapa(0, "Base", "Administração", "settings", "⚙ Administração",
          "Usuários, perfis e responsáveis."),
)
DESTINO_ADMIN = "⚙ Administração"

CSS_CENTRAL = """
<style>
/* ---------- Boas-vindas ---------- */
.qmax-bv { position: relative; display: flex; justify-content: space-between; gap: 24px;
  padding: 26px 30px; border: 1px solid rgba(233, 154, 43, .5); border-radius: 18px;
  background:
    radial-gradient(ellipse 80% 150% at 110% -25%, transparent 60%, rgba(233,154,43,.30) 60.2%, transparent 60.6%),
    radial-gradient(ellipse 82% 155% at 110% -25%, transparent 65%, rgba(233,154,43,.20) 65.2%, transparent 65.5%),
    linear-gradient(120deg, rgba(12, 28, 47, .94), rgba(23, 43, 67, .78));
  animation: qmax-sobe .45s ease-out both; margin-bottom: 8px; }
.qmax-bv-kicker { color: #e99a2b; font-size: .78rem; font-weight: 800; letter-spacing: .16em;
  text-transform: uppercase; }
.qmax-bv-titulo { color: #f7f9fc; font-size: clamp(1.8rem, 3.6vw, 2.7rem); font-weight: 800;
  line-height: 1.1; margin: 6px 0 6px; }
.qmax-bv-copy { color: rgba(247, 249, 252, .8); font-size: 1rem; max-width: 40rem; }
.qmax-bv-chips { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 14px; }
.qmax-chip { display: inline-flex; align-items: center; gap: 6px; padding: 5px 12px;
  border-radius: 999px; font-size: 13px; font-weight: 650; color: #efefef;
  border: 1px solid rgba(220, 60, 61, .6); background: rgba(220, 60, 61, .14); }
.qmax-chip.ok { border-color: rgba(10, 172, 35, .55); background: rgba(10, 172, 35, .12); }
.qmax-bv-logo { flex: 0 0 auto; opacity: .95; }

/* ---------- Linha do tempo ---------- */
.qmax-fluxo-titulo { color: #9c9c9c; font-size: .78rem; font-weight: 800; letter-spacing: .16em;
  text-transform: uppercase; margin: 14px 0 2px; }
[class*="st-key-qmax_etapa_"] { height: 270px !important; min-height: 270px !important;
  max-height: 270px !important; box-sizing: border-box; padding: 16px 16px 12px; border-radius: 16px;
  border: 1px solid rgba(233, 154, 43, .38);
  background: linear-gradient(160deg, rgba(23, 43, 67, .92), rgba(12, 28, 47, .92));
  justify-content: flex-start; gap: 8px !important; overflow: hidden;
  animation: qmax-sobe .45s ease-out both;
  transition: transform .18s ease, border-color .18s ease, box-shadow .18s ease; }
[class*="st-key-qmax_etapa_"]:hover { transform: translateY(-3px); border-color: #e99a2b;
  box-shadow: 0 10px 28px rgba(233, 154, 43, .18); }
.st-key-qmax_etapa_2 { animation-delay: .08s; } .st-key-qmax_etapa_3 { animation-delay: .16s; }
.st-key-qmax_etapa_4 { animation-delay: .24s; } .st-key-qmax_etapa_5 { animation-delay: .32s; }
.qmax-etapa-topo { display: flex; align-items: center; gap: 8px; }
.qmax-etapa-icone { line-height: 1; } .qmax-etapa-icone .qmax-ico { color: #e99a2b; font-size: 22px; }
.qmax-base-titulo .qmax-ico, .qmax-chip .qmax-ico, .qmax-etapa-alerta .qmax-ico { font-size: 16px; vertical-align: -3px; }
.qmax-base-titulo .qmax-ico { color: #e99a2b; }
.qmax-etapa-kicker { color: #e99a2b; font-size: .72rem; font-weight: 800; letter-spacing: .14em;
  text-transform: uppercase; }
.qmax-etapa-titulo { color: #f7f9fc; font-size: 1.02rem; font-weight: 800; margin-top: 6px;
  line-height: 1.2; }
.qmax-etapa-kpi { display: flex; align-items: baseline; gap: 8px; margin-top: 8px; }
.qmax-etapa-kpi .qmax-kpi-valor { font-size: 30px; margin: 0; }
.qmax-etapa-kpi small { color: #9c9c9c; font-size: 12.5px; }
.qmax-etapa-alerta { font-size: 12.5px; font-weight: 650; margin-top: 4px; color: #ff8f8f; }
.qmax-etapa-alerta.ok { color: #6fd37f; }
/* Nada encolhe dentro do card (o texto não invade o botão); o botão vai
   para o rodapé e a descrição ocupa no máximo 2 linhas. */
[class*="st-key-qmax_etapa_"] > div { flex-shrink: 0; }
[class*="st-key-qmax_etapa_"] > div:last-child { margin-top: auto; padding-top: 10px; }
/* O Streamlit usa margem negativa sob blocos de markdown; aqui ela puxava
   o botão para cima da descrição. */
[class*="st-key-qmax_etapa_"] [data-testid="stMarkdown"],
[class*="st-key-qmax_etapa_"] [data-testid="stMarkdownContainer"],
[class*="st-key-qmax_etapa_"] [data-testid="stMarkdownContainer"] > div,
[class*="st-key-qmax_etapa_"] .stMarkdown { margin: 0 !important; }
[class*="st-key-qmax_etapa_"] [data-testid="stElementContainer"] { margin: 0 !important; }
.qmax-etapa-desc { color: rgba(247, 249, 252, .72); font-size: 12.5px; line-height: 1.35;
  margin-top: 6px; display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical;
  overflow: hidden; }
[class*="st-key-qmax_etapa_"] div.stButton > button,
[class*="st-key-qmax_base_"] div.stButton > button {
  min-height: 32px; padding: 2px 10px; border-radius: 9px; font-size: 13px; }
/* Espaçador do mesmo tipo e altura do card: a linha fica reta entre colunas. */
[class*="st-key-qmax_vazio_"] { height: 270px !important; min-height: 270px !important;
  max-height: 270px !important; box-sizing: border-box; overflow: hidden; }

.qmax-no { position: relative; height: 70px; }
.qmax-no .qmax-linha { position: absolute; top: 50%; left: -0.75rem; right: -0.75rem;
  height: 2px; background: #e99a2b; transform: translateY(-50%); transform-origin: left;
  animation: qmax-traco .7s ease-out both; }
.qmax-no.primeiro .qmax-linha { left: -40px; }
.qmax-no.primeiro .qmax-linha { background: linear-gradient(90deg, transparent, #e99a2b 40px); }
.qmax-no.ultimo .qmax-linha { right: -0.75rem; }
.qmax-no .qmax-haste { position: absolute; left: 50%; width: 2px; background: #e99a2b;
  transform: translateX(-50%); }
.qmax-no.acima .qmax-haste { top: -1rem; bottom: 50%; }
.qmax-no.abaixo .qmax-haste { top: 50%; bottom: -1rem; }
.qmax-no .qmax-haste::after { content: ""; position: absolute; left: 50%; width: 9px; height: 9px;
  border-radius: 50%; background: #e99a2b; transform: translateX(-50%); }
.qmax-no.acima .qmax-haste::after { top: 0; }
.qmax-no.abaixo .qmax-haste::after { bottom: 0; }
.qmax-no .qmax-circulo { position: absolute; left: 50%; top: 50%; width: 46px; height: 46px;
  border-radius: 50%; border: 2px solid #e99a2b; background: #172b43; color: #f7f9fc;
  display: grid; place-items: center; font-size: 19px; font-weight: 700;
  transform: translate(-50%, -50%); animation: qmax-pop .45s cubic-bezier(.3, 1.6, .5, 1) both;
  box-shadow: 0 0 0 6px rgba(12, 28, 47, .9); }
.qmax-no .qmax-verbo { position: absolute; left: calc(50% + 32px); color: #e99a2b;
  font-size: .72rem; font-weight: 800; letter-spacing: .16em; text-transform: uppercase; }
.qmax-no.acima .qmax-verbo { top: calc(50% + 6px); }
.qmax-no.abaixo .qmax-verbo { bottom: calc(50% + 6px); }
@keyframes qmax-traco { from { transform: translateY(-50%) scaleX(0); } }
@keyframes qmax-pop { from { transform: translate(-50%, -50%) scale(.3); opacity: 0; } }

/* ---------- Faixa de base ---------- */
[class*="st-key-qmax_base_"] { padding: 12px 16px; border-radius: 14px;
  border: 1px dashed rgba(233, 154, 43, .38); background: rgba(12, 28, 47, .6);
  animation: qmax-sobe .45s .4s ease-out both; }
.qmax-base-titulo { color: #f7f9fc; font-weight: 750; }
.qmax-base-desc { color: rgba(247, 249, 252, .65); font-size: 12.5px; }

/* Telas estreitas: as colunas empilham; some o "zigue-zague". */
@media (max-width: 640px) {
  [class*="st-key-qmax_vazio_"], .qmax-no .qmax-linha, .qmax-no .qmax-haste { display: none; }
  .qmax-no { height: 50px; }
  [class*="st-key-qmax_etapa_"] { height: auto !important; min-height: 0 !important;
    max-height: none !important; }
  .qmax-bv { flex-direction: column; }
}
</style>
"""


def saudacao(agora: datetime) -> str:
    if 5 <= agora.hour < 12:
        return "Bom dia"
    if 12 <= agora.hour < 18:
        return "Boa tarde"
    return "Boa noite"


def _primeiro_nome(nome: str | None) -> str:
    partes = str(nome or "").split()
    return partes[0].capitalize() if partes else ""


def pendencias(indicadores: dict[str, Indicador]) -> list[tuple[str, int, str]]:
    """(título da etapa, quantidade, rótulo) das etapas com alerta aceso."""
    return [
        (etapa.titulo, int(indicador.alerta), indicador.rotulo_alerta)
        for etapa in ETAPAS
        if (indicador := indicadores.get(etapa.destino)) is not None
        and indicador.alerta
    ]


def banner_html(nome: str | None, agora: datetime, indicadores: dict[str, Indicador]) -> str:
    primeiro = _primeiro_nome(nome)
    titulo = f"{saudacao(agora)}, {escape(primeiro)}." if primeiro else f"{saudacao(agora)}."
    itens = pendencias(indicadores)
    if itens:
        chips = "".join(
            f"<span class='qmax-chip' title='{escape(etapa, quote=True)}'>"
            f"{icone_html('warning')} {quantidade} {escape(rotulo)}</span>"
            for etapa, quantidade, rotulo in itens
        )
        copy = "Estes pontos pedem atenção hoje:"
    else:
        chips = "<span class='qmax-chip ok'>" + icone_html("check_circle") + " Nenhuma pendência crítica agora</span>"
        copy = "Tudo em dia nos indicadores acompanhados."
    return (
        "<div class='qmax-bv'><div>"
        f"<div class='qmax-bv-kicker'>Central de indicadores · {agora:%d/%m/%Y}</div>"
        f"<div class='qmax-bv-titulo'>{titulo}</div>"
        f"<div class='qmax-bv-copy'>{copy}</div>"
        f"<div class='qmax-bv-chips'>{chips}</div></div>"
        f"<div class='qmax-bv-logo'>{logo_html('qmax-bv-logo-img', 26)}</div></div>"
    )


def cartao_html(etapa: Etapa, indicador: Indicador | None) -> str:
    topo = (
        "<div class='qmax-etapa-topo'>"
        f"<span class='qmax-etapa-icone'>{icone_html(etapa.icone)}</span>"
        f"<span class='qmax-etapa-kicker'>{etapa.numero:02d} · {escape(etapa.verbo)}</span>"
        "</div>"
        f"<div class='qmax-etapa-titulo'>{escape(etapa.titulo)}</div>"
    )
    if indicador is None:
        return topo + f"<div class='qmax-etapa-desc'>{escape(etapa.descricao)}</div>"
    if indicador.valor is None:
        valor = "<div class='qmax-kpi-valor'>—</div>"
    else:
        valor = (
            f"<div class='qmax-kpi-valor qmax-conta' style='--qmax-alvo:{int(indicador.valor)}' "
            f"role='text' aria-label='{int(indicador.valor)}'></div>"
        )
    alerta = ""
    if indicador.alerta is not None:
        if indicador.alerta > 0:
            alerta = (f"<div class='qmax-etapa-alerta'>{icone_html('warning')} {int(indicador.alerta)} "
                      f"{escape(indicador.rotulo_alerta)}</div>")
        else:
            alerta = (f"<div class='qmax-etapa-alerta ok'>{icone_html('check_circle')} 0 "
                      f"{escape(indicador.rotulo_alerta)}</div>")
    return (
        topo
        + f"<div class='qmax-etapa-kpi'>{valor}<small>{escape(indicador.rotulo)}</small></div>"
        + alerta
        + f"<div class='qmax-etapa-desc'>{escape(etapa.descricao)}</div>"
    )


def no_html(etapa: Etapa, *, acima: bool, primeiro: bool, ultimo: bool) -> str:
    classes = ["qmax-no", "acima" if acima else "abaixo"]
    if primeiro:
        classes.append("primeiro")
    if ultimo:
        classes.append("ultimo")
    atraso = f"style='animation-delay:{.1 + etapa.numero * .08:.2f}s'"
    return (
        f"<div class='{' '.join(classes)}'><span class='qmax-linha'></span>"
        "<span class='qmax-haste'></span>"
        f"<span class='qmax-circulo' {atraso}>{etapa.numero}</span>"
        f"<span class='qmax-verbo'>{escape(etapa.verbo)}</span></div>"
    )


def _espacador(numero: int) -> None:
    # Bloco com conteúdo mínimo: o Streamlit não desenha container vazio.
    with st.container(key=f"qmax_vazio_{numero}"):
        st.markdown("&nbsp;")


def render_central(
    usuario: dict,
    indicadores: dict[str, Indicador],
    navegar: Callable[[str], None],
    *,
    agora: datetime,
    pode_administrar: bool,
) -> None:
    st.markdown(CSS_CENTRAL, unsafe_allow_html=True)
    st.markdown(banner_html(usuario.get("nome"), agora, indicadores), unsafe_allow_html=True)
    st.markdown("<div class='qmax-fluxo-titulo'>Fluxo da qualidade</div>",
                unsafe_allow_html=True)

    colunas = st.columns(len(ETAPAS), gap="small")
    for indice, (coluna, etapa) in enumerate(zip(colunas, ETAPAS)):
        acima = indice % 2 == 0
        no = no_html(etapa, acima=acima, primeiro=indice == 0,
                     ultimo=indice == len(ETAPAS) - 1)
        with coluna:
            if not acima:
                _espacador(etapa.numero)
                st.markdown(no, unsafe_allow_html=True)
            with st.container(key=f"qmax_etapa_{etapa.numero}"):
                st.markdown(cartao_html(etapa, indicadores.get(etapa.destino)),
                            unsafe_allow_html=True)
                if st.button("Abrir →", key=f"qmax_ir_{etapa.numero}", width="stretch"):
                    navegar(etapa.destino)
            if acima:
                st.markdown(no, unsafe_allow_html=True)
                _espacador(etapa.numero)

    base = [b for b in BASE if b.destino != DESTINO_ADMIN or pode_administrar]
    st.markdown("<div class='qmax-fluxo-titulo'>Base do sistema</div>", unsafe_allow_html=True)
    for indice, (coluna, item) in enumerate(zip(st.columns(max(len(base), 2)), base)):
        with coluna, st.container(key=f"qmax_base_{indice}"):
            texto, botao = st.columns([3, 1], vertical_alignment="center")
            texto.markdown(
                f"<div class='qmax-base-titulo'>{icone_html(item.icone)} {escape(item.titulo)}</div>"
                f"<div class='qmax-base-desc'>{escape(item.descricao)}</div>",
                unsafe_allow_html=True,
            )
            if botao.button("Abrir →", key=f"qmax_ir_base_{indice}", width="stretch"):
                navegar(item.destino)


__all__ = [
    "BASE", "CSS_CENTRAL", "ETAPAS", "Etapa", "Indicador", "banner_html", "cartao_html",
    "no_html", "pendencias", "render_central", "saudacao",
]
