"""Kit visual compartilhado do SGQ (só apresentação).

Usado por todos os módulos para terem a mesma cara e o mesmo ritmo:
- ``CSS_GLOBAL``: cabeçalho compacto, botão primário dourado, cards de KPI,
  barra de abas, transições (sem a tela "apagada" do Streamlit);
- ``css_entrada_painel``: animação de entrada ao trocar de painel;
- ``cartoes_html``: cards de KPI (números inteiros contam até o valor);
- ``barra_abas`` + ``area_secao``: navegação por abas com fade na troca;
- ``recarregar``: roda de novo só o fragmento quando possível;
- ``estilizar_figura``: tema Plotly único (fundo transparente, tinta neutra).
"""

from __future__ import annotations

from html import escape
import re
from typing import Any, Callable, Iterable

import streamlit as st
from streamlit.errors import StreamlitAPIException

TINTA = "#efefef"
TINTA_2 = "#9c9c9c"
GRADE = "rgba(255,255,255,0.07)"
EIXO = "#474747"
SUPERFICIE = "#0c1c2f"
AZUL = "#338ced"
LARANJA = "#e76624"
AQUA = "#00a888"
OURO = "#e99a2b"
CINZA = "#7f8c9a"
SEQUENCIAL = [[0.0, "#1757ac"], [1.0, "#84b9f3"]]
CONFIG_PLOTLY = {"displaylogo": False, "modeBarButtonsToRemove": ["lasso2d", "select2d"]}

CSS_GLOBAL = """
<style>
/* ---------- Ritmo geral ---------- */
[data-testid="stMainBlockContainer"] { padding-top: 4.2rem !important; padding-bottom: 2rem; }
.header-blue { padding: 8px 14px !important; font-size: 19px !important;
  margin-bottom: 10px !important; letter-spacing: 1.5px !important; }
/* Sem o conteúdo "apagado" enquanto o Streamlit processa. */
.stElementContainer[data-stale="true"], [data-stale="true"] { opacity: 1 !important;
  transition: none !important; }
/* Barra fina dourada no topo enquanto processa (feedback sem apagar a tela). */
body:has([data-stale="true"]) [data-testid="stHeader"]::after {
  content: ""; position: fixed; top: 0; left: 0; height: 3px; width: 35%;
  background: linear-gradient(90deg, transparent, #e99a2b, transparent);
  animation: qmax-carga 1s ease-in-out infinite; z-index: 999999; }
@keyframes qmax-carga { from { transform: translateX(-100%); } to { transform: translateX(320%); } }

/* ---------- Botão primário na cor da marca ---------- */
button[data-testid="stBaseButton-primary"],
button[data-testid="stBaseButton-primaryFormSubmit"] {
  background: #e99a2b !important; border: 1px solid #e99a2b !important;
  color: #0c1c2f !important; font-weight: 700 !important;
  transition: transform .12s ease, box-shadow .15s ease, background .15s ease !important; }
button[data-testid="stBaseButton-primary"]:hover,
button[data-testid="stBaseButton-primaryFormSubmit"]:hover {
  background: #f2aa45 !important; box-shadow: 0 6px 18px rgba(233, 154, 43, .35) !important;
  transform: translateY(-1px); }
button[data-testid="stBaseButton-primary"] p,
button[data-testid="stBaseButton-primaryFormSubmit"] p { color: #0c1c2f !important; }
button:active { transform: translateY(1px) scale(.99); }

/* ---------- Cards de KPI ---------- */
.qmax-kpis { display: grid; grid-template-columns: repeat(var(--qmax-colunas, 5), minmax(0, 1fr));
  gap: 12px; margin: 2px 0 8px; }
@media (max-width: 1000px) { .qmax-kpis { grid-template-columns: repeat(2, minmax(0, 1fr)); } }
.qmax-kpi { background: rgba(12, 28, 47, .88); border: 1px solid rgba(233, 154, 43, .28);
  border-radius: 12px; padding: 11px 14px 12px; animation: qmax-sobe .35s ease-out both;
  transition: border-color .15s ease, transform .15s ease; }
.qmax-kpi:hover { border-color: rgba(233, 154, 43, .7); transform: translateY(-2px); }
.qmax-kpi:nth-child(2) { animation-delay: .04s; } .qmax-kpi:nth-child(3) { animation-delay: .08s; }
.qmax-kpi:nth-child(4) { animation-delay: .12s; } .qmax-kpi:nth-child(5) { animation-delay: .16s; }
.qmax-kpi:nth-child(6) { animation-delay: .20s; }
.qmax-kpi.alerta { border-color: rgba(220, 60, 61, .6); }
.qmax-kpi.atencao { border-color: rgba(251, 179, 21, .55); }
.qmax-kpi.bom { border-color: rgba(10, 172, 35, .55); }
.qmax-kpi-topo { display: flex; align-items: center; gap: 6px; font-size: 12px;
  color: #9c9c9c; text-transform: uppercase; letter-spacing: .4px; font-weight: 600; }
.qmax-kpi-valor { font-size: 30px; font-weight: 700; color: #efefef; line-height: 1.15;
  margin-top: 4px; }
.qmax-kpi-ctx { font-size: 12.5px; color: #9c9c9c; margin-top: 2px; }
.qmax-barra { height: 6px; background: rgba(255, 255, 255, .10); border-radius: 3px;
  margin-top: 8px; overflow: hidden; }
.qmax-barra > span { display: block; height: 100%; background: #0aac23; border-radius: 3px;
  transform-origin: left; animation: qmax-enche .7s ease-out both; }
@keyframes qmax-enche { from { transform: scaleX(0); } }
/* Números inteiros contam até o valor (Chrome/Edge; nos demais aparece direto). */
@property --qmax-n { syntax: '<integer>'; initial-value: 0; inherits: false; }
.qmax-conta { --qmax-n: var(--qmax-alvo); counter-reset: qmax var(--qmax-n);
  animation: qmax-conta .9s cubic-bezier(.2, .7, .2, 1) both; }
.qmax-conta::after { content: counter(qmax); }
@keyframes qmax-conta { from { --qmax-n: 0; } }

/* ---------- Barra de abas (segmented control) ---------- */
[class*="st-key-qmax_abas_"], [class*="st-key-qmax_abas_"] [data-testid="stButtonGroup"] {
  width: 100% !important; }
[class*="st-key-qmax_abas_"] div:has(> button[data-variant="segmented_control"]) {
  display: flex; flex-wrap: wrap; gap: 4px; width: 100%;
  max-width: none !important;
  background: rgba(12, 28, 47, .88); border: 1px solid rgba(233, 154, 43, .28);
  border-radius: 12px; padding: 4px; }
[class*="st-key-qmax_abas_"] button[data-variant="segmented_control"] {
  border: none !important; border-radius: 9px !important; background: transparent !important;
  color: #c9d3df !important; font-weight: 600; min-height: 38px; padding: 0 14px !important;
  box-shadow: none !important; transition: background-color .18s ease, color .18s ease; }
[class*="st-key-qmax_abas_"] button[data-variant="segmented_control"]:hover {
  background: rgba(233, 154, 43, .12) !important; color: #ffffff !important; }
[class*="st-key-qmax_abas_"] button[data-variant="segmented_control"][aria-checked="true"] {
  background: #e99a2b !important; color: #0c1c2f !important;
  box-shadow: 0 4px 14px rgba(233, 154, 43, .28) !important; }
[class*="st-key-qmax_abas_"] button[data-variant="segmented_control"] p {
  color: inherit !important; }

/* ---------- Abas internas (st.tabs) e pílulas ---------- */
[data-testid="stTab"]:hover, [data-testid="stTab"]:hover p { color: #ffffff !important; }
[data-testid="stTab"][aria-selected="true"], [data-testid="stTab"][aria-selected="true"] p {
  color: #e99a2b !important; font-weight: 650; }
[data-testid="stTabs"] .react-aria-SelectionIndicator { background-color: #e99a2b !important; }
button[data-variant="pills"]:hover { border-color: #e99a2b !important; color: #ffffff !important; }
button[data-variant="pills"][aria-checked="true"], button[data-variant="pills"][aria-pressed="true"] {
  background: rgba(233, 154, 43, .18) !important; border-color: #e99a2b !important;
  color: #ffffff !important; }
button[data-variant="pills"] p { color: inherit !important; }
[data-testid="stMultiSelect"] [data-tag] { background: rgba(233, 154, 43, .22) !important;
  border: 1px solid rgba(233, 154, 43, .65) !important; color: #f7f9fc !important; }

/* ---------- Seção nova entra com fade curto ---------- */
[class*="st-key-qmax_sec_"] { animation: qmax-entrada .22s ease-out; }
@keyframes qmax-entrada { from { opacity: 0; transform: translateY(6px); } to { opacity: 1; transform: none; } }
@keyframes qmax-sobe { from { opacity: 0; transform: translateY(8px); } to { opacity: 1; transform: none; } }

/* ---------- Ícones de linha em HTML próprio ---------- */
.qmax-ico { font-family: "Material Symbols Rounded"; font-weight: normal; font-style: normal;
  font-size: 1.25em; line-height: 1; letter-spacing: normal; text-transform: none;
  display: inline-block; vertical-align: -0.22em; white-space: nowrap; direction: ltr;
  -webkit-font-feature-settings: "liga"; font-feature-settings: "liga";
  -webkit-font-smoothing: antialiased; }
.qmax-kpi-topo .qmax-ico { color: #e99a2b; font-size: 18px; }

/* ---------- Selos e destaques ---------- */
.qmax-foco { display: inline-block; background: rgba(51, 140, 237, .16);
  border: 1px solid rgba(51, 140, 237, .55); color: #efefef; border-radius: 999px;
  padding: 4px 12px; font-size: 14px; margin-top: 4px; animation: qmax-sobe .25s ease-out; }
.qmax-nivel { border-radius: 10px; padding: 10px 14px; font-size: 14px; color: #efefef;
  border: 1px solid; }
.qmax-nivel b { font-size: 22px; margin-right: 6px; }
.qmax-nivel.critico { background: rgba(220, 60, 61, .14); border-color: rgba(220, 60, 61, .6);
  animation: qmax-pulso 2.4s ease-in-out infinite; }
.qmax-nivel.atencao { background: rgba(251, 179, 21, .10); border-color: rgba(251, 179, 21, .5); }
@keyframes qmax-pulso { 50% { box-shadow: 0 0 0 4px rgba(220, 60, 61, .18); } }

@media (prefers-reduced-motion: reduce) {
  *, *::before, *::after { animation: none !important; transition: none !important; }
}
</style>
"""


# ---------------------------------------------------------------------------
# Ícones de linha (Material Symbols Rounded, a mesma fonte do Streamlit) no
# lugar de emojis: herdam a cor do texto e combinam com o tema escuro.
# ---------------------------------------------------------------------------

ICONES = {
    "📊": "bar_chart", "🔧": "build", "🚨": "crisis_alert", "👥": "groups",
    "⏱": "timer", "📄": "description", "📈": "show_chart", "🧹": "cleaning_services",
    "📥": "upload_file", "🐞": "bug_report", "🔌": "cable", "🔁": "repeat",
    "🎯": "filter_center_focus", "✕": "close", "💡": "lightbulb", "⚡": "bolt",
    "📋": "assignment", "✅": "check_circle", "⚪": "radio_button_unchecked", "🎓": "school",
    "⬇": "download", "✓": "check", "🚫": "block", "↩": "undo", "⚠": "warning",
    "🔴": "error", "🟢": "check_circle", "🟡": "schedule", "🔵": "info", "🟠": "warning",
    "⚙": "settings", "✏": "edit", "➕": "add_circle", "✔": "check", "✖": "close",
    "📜": "history", "🧾": "receipt_long", "🗂": "folder_open", "📅": "calendar_month",
    "🔎": "search", "🚦": "traffic", "📏": "straighten", "🗄": "inventory_2", "🔄": "sync",
    "👆": "touch_app", "📦": "inventory_2", "💰": "payments", "⏳": "hourglass_top",
    "📨": "mail", "🗓": "event", "🏭": "factory", "✍": "edit_note", "🏷": "sell",
    "📝": "edit_note", "➡": "arrow_forward", "✉": "mail", "🔑": "key",
    "🔔": "notifications", "🔢": "pin", "⏸": "pause", "▶": "play_arrow",
    "🚀": "rocket_launch", "🔖": "bookmark", "🧮": "calculate", "📉": "trending_down",
    "📤": "send", "👯": "content_copy", "🔬": "biotech", "📐": "rule", "🧩": "extension",
    "📌": "push_pin", "←": "arrow_back", "⬅": "arrow_back", "☑": "task_alt",
    "👍": "thumb_up", "🔺": "arrow_upward", "🚧": "construction", "🗃": "archive",
    "🏁": "flag", "💭": "lightbulb", "👤": "person", "🔒": "lock", "↔": "swap_horiz",
    "📂": "folder_open", "💬": "chat",
}

# Cores de situação (texto colorido nas tabelas; nunca só a cor: a palavra fica).
COR_CRITICO = "#ff6b6e"
COR_ATENCAO = "#f5a524"
COR_OBSERVAR = "#e8c547"
COR_BOM = "#3ccf6e"
COR_NEUTRO = "#9c9c9c"
COR_INFO = "#5ea8f2"

# Cor de cada rótulo de situação nas tabelas (usado com ``colorir``).
COR_SITUACAO = {
    "Atrasada": COR_CRITICO, "Atrasado": COR_CRITICO, "Em atraso": COR_CRITICO,
    "Crítica": COR_CRITICO, "Vencido": COR_CRITICO, "Vencida": COR_ATENCAO,
    "Prazo próximo": COR_OBSERVAR, "A vencer": COR_OBSERVAR, "Em andamento": COR_OBSERVAR,
    "Programado": COR_OBSERVAR, "Pendente": COR_INFO, "No prazo": COR_BOM,
    "Concluído": COR_BOM, "Implementado": COR_BOM, "Sem prazo": COR_NEUTRO,
    "Sem próxima calibração": COR_NEUTRO,
}

# Bolinhas de situação viram ícone na cor da situação (cards de KPI).
_COR_ICONE = {"🔴": COR_CRITICO, "🟢": COR_BOM, "🟡": COR_OBSERVAR, "🔵": COR_INFO,
              "🟠": COR_ATENCAO, "⚪": COR_NEUTRO}

_EMOJI_INICIAL = re.compile(r"^\s*([^\w\s(\"'«“])\ufe0f?\s*")


def material(nome: str) -> str:
    """Ícone para rótulos do Streamlit (abas, botões, caption, markdown)."""
    return f":material/{nome}:"


def icone_html(nome: str, cor: str | None = None) -> str:
    """Ícone dentro de HTML próprio (cards, selos)."""
    estilo = f" style='color:{escape(cor, quote=True)}'" if cor else ""
    return f"<span class='qmax-ico'{estilo} aria-hidden='true'>{escape(nome)}</span>"


def emoji_inicial(texto: str) -> tuple[str, str] | None:
    """(emoji, resto) quando o texto começa por um emoji mapeado."""
    achado = _EMOJI_INICIAL.match(str(texto))
    if achado and achado.group(1) in ICONES:
        return achado.group(1), str(texto)[achado.end():]
    return None


def sem_emoji(texto: str) -> str:
    """Tira o emoji mapeado do começo (células de tabela, opções de lista)."""
    partes = emoji_inicial(texto)
    return partes[1] if partes else str(texto)


def icone_emoji_html(emoji: str) -> str:
    """Emoji mapeado → ícone de linha em HTML (bolinhas mantêm a cor)."""
    emoji = emoji.replace("\ufe0f", "")
    if emoji in ICONES:
        return icone_html(ICONES[emoji], _COR_ICONE.get(emoji))
    return escape(emoji)


def rotulo_material(texto: str) -> str:
    """Troca o emoji inicial do rótulo pelo ícone de linha equivalente."""
    achado = _EMOJI_INICIAL.match(texto)
    if achado and achado.group(1) in ICONES:
        return f"{material(ICONES[achado.group(1)])} {texto[achado.end():]}"
    return texto


def colorir(tabela, cores: dict[str, Any]):
    """Styler com o texto das colunas de situação na cor de cada valor.
    ``cores``: {coluna: {valor: cor} ou função valor → cor/None}; o resto fica neutro."""
    estilo = tabela.style
    for coluna, mapa in cores.items():
        if coluna not in tabela.columns:
            continue
        cor_de = mapa if callable(mapa) else mapa.get
        estilo = estilo.map(
            lambda valor, cor_de=cor_de: (f"color: {cor}; font-weight: 600"
                                          if (cor := cor_de(valor)) else ""), subset=[coluna])
    return estilo


def colorir_coluna(tabela, coluna: str, cores: Iterable[str | None]):
    """Styler com ``coluna`` colorida linha a linha (cor vinda de outra coluna)."""
    cores = list(cores)
    return tabela.style.apply(
        lambda _: [f"color: {c}; font-weight: 600" if c else "" for c in cores],
        subset=[coluna])


def _slug(texto: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", texto.lower()).strip("_") or "x"


def css_entrada_painel(painel: str) -> str:
    """Animação de entrada do conteúdo principal. Um nome de keyframes por
    painel: ao trocar de painel o nome muda e o navegador refaz a animação."""
    nome = f"qmax_painel_{_slug(painel)}"
    return (
        "<style>"
        f"@keyframes {nome} {{ from {{ opacity: 0; transform: translateY(10px); }}"
        " to { opacity: 1; transform: none; } }"
        f"[data-testid=\"stMainBlockContainer\"] {{ animation: {nome} .32s ease-out; }}"
        "@media (prefers-reduced-motion: reduce) {"
        " [data-testid=\"stMainBlockContainer\"] { animation: none; } }"
        "</style>"
    )


def numero_br(valor: float, casas: int = 1) -> str:
    return f"{valor:.{casas}f}".replace(".", ",")


def _valor_html(valor: Any) -> str:
    if isinstance(valor, int) and not isinstance(valor, bool) and 0 <= valor < 10**9:
        return (f"<div class='qmax-kpi-valor qmax-conta' style='--qmax-alvo:{valor}' "
                f"role='text' aria-label='{valor}'></div>")
    return f"<div class='qmax-kpi-valor'>{escape(str(valor))}</div>"


def _icone_kpi(icone: str) -> str:
    """``:material/nome:`` ou emoji mapeado viram ícone de linha."""
    achado = re.fullmatch(r":material/([a-z0-9_]+):", str(icone))
    return icone_html(achado.group(1)) if achado else icone_emoji_html(str(icone).strip())


def cartoes_html(itens: Iterable[dict[str, Any]]) -> str:
    """Cards de KPI. Cada item: ``icone``, ``rotulo``, ``valor``; opcionais
    ``contexto``, ``progresso`` (0–1), ``dica`` e ``tom`` (alerta/atencao/bom)."""
    blocos = []
    itens = list(itens)
    for item in itens:
        barra = ""
        if item.get("progresso") is not None:
            largura = max(0.0, min(1.0, float(item["progresso"]))) * 100
            barra = f"<div class='qmax-barra'><span style='width:{largura:.0f}%'></span></div>"
        dica = f" title='{escape(item['dica'], quote=True)}'" if item.get("dica") else ""
        tom = f" {item['tom']}" if item.get("tom") in ("alerta", "atencao", "bom") else ""
        blocos.append(
            f"<div class='qmax-kpi{tom}'{dica}><div class='qmax-kpi-topo'>"
            f"{_icone_kpi(item['icone'])} "
            f"{escape(str(item['rotulo']))}</div>{_valor_html(item['valor'])}"
            f"<div class='qmax-kpi-ctx'>{escape(str(item.get('contexto', '')))}</div>{barra}</div>"
        )
    return (f"<div class='qmax-kpis' style='--qmax-colunas:{max(1, min(len(itens), 6))}'>"
            f"{''.join(blocos)}</div>")


def kpis(itens: Iterable[dict[str, Any]]) -> None:
    st.markdown(cartoes_html(itens), unsafe_allow_html=True)


def barra_abas(secoes: list[str], chave: str, *, gestao: Iterable[str] = (),
               icones: bool = True) -> str:
    """Navegação por abas. Clicar de novo na aba ativa não a desmarca; as
    abas em ``gestao`` vão para a direita, depois de um divisor (só quando
    a barra cabe em uma linha; quebrada em duas, o grupo ficaria partido)."""
    chave_widget = f"qmax_abas_{chave}"
    ultima = f"_qmax_abas_{chave}_ultima"
    if st.session_state.get(chave_widget) not in secoes:
        anterior = st.session_state.get(ultima)
        st.session_state[chave_widget] = anterior if anterior in secoes else secoes[0]
    gestao = [s for s in secoes if s in set(gestao)]
    if gestao and len(gestao) < len(secoes):
        # Largura estimada das abas + menu lateral e margens da página.
        largura = int(sum(len(s) * 6.9 + 32 for s in secoes)) + 480
        posicao = secoes.index(gestao[0]) + 1
        seletor = (f".st-key-{chave_widget} button[data-variant=\"segmented_control\"]"
                   f":nth-of-type({posicao})")
        st.markdown(
            f"<style>@media (min-width: {largura}px) {{ {seletor} {{ margin-left: auto; position: relative; }}"
            f"{seletor}::before {{ content: ''; position: absolute; left: -6px; top: 8px; "
            "bottom: 8px; border-left: 1px solid rgba(233, 154, 43, .35); } }</style>",
            unsafe_allow_html=True,
        )
    secao = st.segmented_control("Seção", secoes, key=chave_widget,
                                 label_visibility="collapsed",
                                 format_func=rotulo_material if icones else str)
    secao = secao or st.session_state.get(ultima) or secoes[0]
    st.session_state[ultima] = secao
    return secao


def area_secao(chave: str, secao: str):
    """Container da seção: chave nova por aba → o conteúdo entra com fade."""
    return st.container(key=f"qmax_sec_{chave}_{_slug(secao)}")


def recarregar(*caches: Callable[..., Any]) -> None:
    """Limpa os caches indicados e roda de novo só o fragmento atual
    (ou o app inteiro, se a execução atual não for de um fragmento)."""
    for cache in caches:
        cache.clear()
    try:
        st.rerun(scope="fragment")
    except StreamlitAPIException:
        st.rerun()


def estilizar_figura(figura, titulo: str | None, altura: int, **extra):
    """Tema Plotly do SGQ: fundo transparente, tinta neutra, grade discreta."""
    figura.update_layout(
        title=dict(text=titulo, font=dict(size=15, color=TINTA), x=0, xanchor="left")
        if titulo else None,
        height=altura, margin=dict(l=8, r=8, t=46 if titulo else 12, b=8),
        paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)",
        font=dict(color=TINTA, size=13, family="system-ui, -apple-system, 'Segoe UI', sans-serif"),
        hoverlabel=dict(bgcolor=SUPERFICIE, font_size=13, font_color=TINTA),
        legend=dict(orientation="h", x=1, xanchor="right", y=1.02, yanchor="bottom",
                    title_text="", font=dict(color=TINTA_2)),
        barcornerradius=4, bargap=0.28, **extra,
    )
    figura.update_xaxes(gridcolor=GRADE, linecolor=EIXO, tickfont_color=TINTA_2,
                        zeroline=False, title_font_color=TINTA_2)
    figura.update_yaxes(gridcolor=GRADE, linecolor=EIXO, tickfont_color=TINTA_2,
                        zeroline=False, title_font_color=TINTA_2)
    return figura


__all__ = [
    "AQUA", "AZUL", "CINZA", "CONFIG_PLOTLY", "CSS_GLOBAL", "EIXO", "GRADE", "LARANJA",
    "OURO", "SEQUENCIAL", "SUPERFICIE", "TINTA", "TINTA_2", "area_secao", "barra_abas",
    "cartoes_html", "css_entrada_painel", "estilizar_figura", "kpis", "numero_br",
    "recarregar",
]
