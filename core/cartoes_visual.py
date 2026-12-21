"""Figuras e auxiliares visuais dos Cartões Q-MAX (só apresentação).

Cores de status são reservadas (vencida, sem prazo, concluída); contagens por
categoria usam uma cor só. Todas as barras têm o valor escrito.
"""

from __future__ import annotations

from datetime import date

import pandas as pd
import plotly.graph_objects as go

from core.ui_feedback import STATUS_CORES
from core.ui_kit import AZUL, CINZA, OURO, TINTA_2, estilizar_figura

MESES = ["Jan", "Fev", "Mar", "Abr", "Mai", "Jun", "Jul", "Ago", "Set", "Out", "Nov", "Dez"]
SITUACOES = {  # situação → (rótulo no plural, cor)
    "CONCLUÍDA": ("Concluídas", STATUS_CORES["CONCLUÍDO"]),
    "NO PRAZO": ("No prazo", AZUL),
    "SEM PRAZO": ("Sem prazo", CINZA),
    "VENCIDA": ("Vencidas", STATUS_CORES["VENCIDO"]),
}
PERIODO_12_MESES = "Últimos 12 meses"
PERIODO_TUDO = "Todo o histórico"


def _datas(tabela: pd.DataFrame) -> pd.Series:
    return pd.to_datetime(tabela["Data"], errors="coerce")


def rotulo_mes(mes: pd.Period) -> str:
    return f"{MESES[mes.month - 1]}/{mes.year}"


def periodos(tabela: pd.DataFrame) -> list[str]:
    """Opções do filtro único de período; os meses com cartões vêm do mais
    recente para o mais antigo."""
    meses = sorted(_datas(tabela).dropna().dt.to_period("M").unique(), reverse=True)
    return [PERIODO_12_MESES, PERIODO_TUDO, *(rotulo_mes(m) for m in meses)]


def filtrar_periodo(tabela: pd.DataFrame, periodo: str, hoje: date) -> pd.DataFrame:
    if periodo == PERIODO_TUDO or tabela.empty:
        return tabela
    meses = _datas(tabela).dt.to_period("M")
    if periodo == PERIODO_12_MESES:
        return tabela[meses > pd.Period(hoje, freq="M") - 12]
    nome, ano = periodo.split("/")
    return tabela[meses == pd.Period(year=int(ano), month=MESES.index(nome) + 1, freq="M")]


def _pct(valor: int, total: int) -> str:
    return f"{valor / total * 100:.0f}%" if total else "0%"


def figura_cartoes_mes(tabela: pd.DataFrame) -> go.Figure:
    """Cartões por mês da observação, empilhados pela situação de hoje."""
    base = pd.DataFrame({"Mês": _datas(tabela).dt.to_period("M"),
                         "Situação": tabela["Situação"]}).dropna()
    contagem = base.groupby(["Mês", "Situação"]).size().unstack(fill_value=0)
    contagem = contagem.reindex(
        pd.period_range(contagem.index.min(), contagem.index.max(), freq="M"), fill_value=0)
    rotulos = [rotulo_mes(m) for m in contagem.index]
    figura = go.Figure()
    for situacao, (nome, cor) in SITUACOES.items():
        if situacao in contagem:
            figura.add_bar(x=rotulos, y=contagem[situacao], name=nome, marker_color=cor,
                           hovertemplate="%{x}: %{y} " + nome.lower() + "<extra></extra>")
    totais = contagem[[s for s in SITUACOES if s in contagem]].sum(axis=1)
    figura.add_scatter(
        x=rotulos, y=totais, mode="text", text=[str(int(t)) if t else "" for t in totais],
        textposition="top center", textfont=dict(color=TINTA_2, size=12),
        showlegend=False, hoverinfo="skip", cliponaxis=False,
    )
    estilizar_figura(figura, "Cartões por mês e situação atual", 350, barmode="stack")
    figura.update_xaxes(type="category")
    figura.update_yaxes(title_text="Cartões", rangemode="tozero")
    return figura


def figura_vencidas_setor(vencidas: pd.DataFrame) -> go.Figure:
    """Ações vencidas por setor, separando as que nunca foram cobradas."""
    base = pd.DataFrame({"Setor": vencidas["Setor"], "Cobrada": vencidas["Cobranças"] > 0})
    contagem = base.groupby(["Setor", "Cobrada"]).size().unstack(fill_value=0)
    contagem = contagem.reindex(columns=[False, True], fill_value=0)
    contagem["Total"] = contagem.sum(axis=1)
    contagem = contagem.sort_values("Total")
    total = int(contagem["Total"].sum())
    figura = go.Figure()
    for cobrada, nome, cor in ((False, "Nunca cobradas", STATUS_CORES["VENCIDO"]),
                               (True, "Já cobradas", STATUS_CORES["A VENCER"])):
        if contagem[cobrada].sum():
            figura.add_bar(x=contagem[cobrada], y=contagem.index, orientation="h", name=nome,
                           marker_color=cor, showlegend=True,
                           hovertemplate="%{y}: %{x} " + nome.lower() + "<extra></extra>")
    figura.add_scatter(
        x=contagem["Total"], y=contagem.index, mode="text",
        text=[f"  {n} ({_pct(n, total)})" for n in contagem["Total"]],
        textposition="middle right", showlegend=False, hoverinfo="skip", cliponaxis=False,
    )
    estilizar_figura(figura, "Ações vencidas por setor", max(280, 32 * len(contagem) + 80),
                     barmode="stack")
    figura.update_xaxes(visible=False, range=[0, contagem["Total"].max() * 1.3])
    figura.update_yaxes(automargin=True)
    return figura


def figura_gestores(grupo: pd.DataFrame) -> go.Figure:
    """Realizado (barra) contra o target (traço) de cada gestor."""
    dados = grupo.sort_values("Atingimento")
    figura = go.Figure(go.Bar(
        x=dados["Realizado"], y=dados["Gestor"], orientation="h", name="Realizado",
        marker_color=AZUL, hovertemplate="%{y}: %{x} realizado(s)<extra></extra>",
    ))
    figura.add_scatter(
        x=dados["Target"], y=dados["Gestor"], mode="markers", name="Target",
        marker=dict(symbol="line-ns", size=20, line=dict(width=3, color=OURO)),
        hovertemplate="%{y}: target %{x:.1f}<extra></extra>",
    )
    maximo = max(float(dados[["Realizado", "Target"]].max().max()), 1.0)
    figura.add_scatter(
        x=dados[["Realizado", "Target"]].max(axis=1) + maximo * 0.02, y=dados["Gestor"],
        mode="text", textposition="middle right", showlegend=False, hoverinfo="skip",
        text=[f"{r} de {t:.0f} ({a:.0%})" for r, t, a in
              zip(dados["Realizado"], dados["Target"], dados["Atingimento"])],
        cliponaxis=False,
    )
    estilizar_figura(figura, "Realizado × target por gestor", max(230, 44 * len(dados) + 90))
    figura.update_xaxes(visible=False, range=[0, maximo * 1.3])
    figura.update_yaxes(automargin=True)
    return figura


def figura_evolucao(evolucao: pd.DataFrame, ano: int, hoje: date) -> go.Figure:
    """Realizado dos gerentes por mês contra o target; meses futuros só
    mostram o target."""
    rotulos = [MESES[m - 1] for m in evolucao["Mês"]]
    passados = [date(ano, int(m), 1) <= hoje for m in evolucao["Mês"]]
    realizado = [r if ok else None for r, ok in zip(evolucao["Realizado"], passados)]
    figura = go.Figure(go.Bar(
        x=rotulos, y=realizado, name="Realizado", marker_color=AZUL,
        text=["" if r is None else str(int(r)) for r in realizado], textposition="outside",
        cliponaxis=False, hovertemplate="%{x}: %{y} realizado(s)<extra></extra>",
    ))
    figura.add_scatter(
        x=rotulos, y=evolucao["Target"], mode="lines", name="Target",
        line=dict(color=OURO, width=2, shape="hvh"),
        hovertemplate="%{x}: target %{y:.0f}<extra></extra>",
    )
    estilizar_figura(figura, f"Evolução mensal de {ano} (gerentes)", 320)
    figura.update_xaxes(type="category")
    figura.update_yaxes(title_text="Cartões", rangemode="tozero")
    return figura


__all__ = [
    "MESES", "PERIODO_12_MESES", "PERIODO_TUDO", "SITUACOES", "figura_cartoes_mes",
    "figura_evolucao", "figura_gestores", "figura_vencidas_setor", "filtrar_periodo",
    "periodos", "rotulo_mes",
]
