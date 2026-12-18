"""Camada visual do FTQ: figuras Plotly e cards (só apresentação).

Recebe as tabelas já calculadas por ``core.ftq_analise`` — nenhuma regra de
negócio aqui. Cores: paleta categórica validada para fundo escuro (azul,
laranja), rampa sequencial azul para magnitude, dourado da marca para
média/acumulado; texto sempre em tinta neutra, nunca na cor da série.
"""

from __future__ import annotations

from typing import Iterable

import pandas as pd
import plotly.graph_objects as go

from core.ui_kit import (
    AQUA,
    AZUL,
    CINZA,
    CONFIG_PLOTLY as CONFIG,
    EIXO,
    LARANJA,
    OURO,
    SEQUENCIAL,
    SUPERFICIE,
    TINTA,
    TINTA_2,
    cartoes_html,
    estilizar_figura as _layout,
    numero_br,
)

CALOR = [[0.0, "#14263b"], [0.001, "#0f4a96"], [0.5, "#338ced"], [1.0, "#b6d5f8"]]
_ORDEM_TURNOS = [AZUL, LARANJA, AQUA]
DIAS_SEMANA = ["Seg", "Ter", "Qua", "Qui", "Sex", "Sáb", "Dom"]


def _abreviar(texto: str, limite: int = 18) -> str:
    texto = str(texto)
    return texto if len(texto) <= limite else texto[: limite - 1] + "…"


def cores_turno(turnos: Iterable[str]) -> dict[str, str]:
    """Cor fixa por turno (segue a entidade, não a posição)."""
    cores, proxima = {}, 0
    for turno in sorted(turnos):
        if turno.startswith("("):
            cores[turno] = CINZA
        else:
            cores[turno] = _ORDEM_TURNOS[proxima % len(_ORDEM_TURNOS)]
            proxima += 1
    return cores


def figura_diaria(tendencia: pd.DataFrame) -> go.Figure:
    """Barras empilhadas por turno + total do dia + média móvel de 7 dias."""
    tabela = tendencia.pivot_table(index="Dia", columns="turno", values="Defeitos",
                                   aggfunc="sum", fill_value=0)
    tabela.index = pd.to_datetime(tabela.index)
    dias = pd.date_range(tabela.index.min(), tabela.index.max(), freq="D")
    tabela = tabela.reindex(dias, fill_value=0)
    total = tabela.sum(axis=1)
    media = total.rolling(7, min_periods=1).mean()
    figura = go.Figure()
    for turno, cor in cores_turno(tabela.columns).items():
        figura.add_bar(x=dias, y=tabela[turno], name=turno, marker_color=cor,
                       marker_line=dict(color=SUPERFICIE, width=1),
                       hovertemplate=f"%{{x|%d/%m}} · {turno}: %{{y}}<extra></extra>")
    figura.add_scatter(
        x=dias, y=total, mode="text", showlegend=False, hoverinfo="skip",
        text=[str(int(v)) if v and len(dias) <= 62 else "" for v in total],
        textposition="top center", textfont=dict(color=TINTA_2, size=11),
    )
    figura.add_scatter(
        x=dias, y=media, mode="lines", name="Média móvel 7 dias",
        line=dict(color=OURO, width=2),
        hovertemplate="%{x|%d/%m} · média 7 dias: %{y:.1f}<extra></extra>",
    )
    _layout(figura, "Defeitos por dia", 330, barmode="stack")
    figura.update_xaxes(tickformat="%d/%m", showgrid=False)
    figura.update_yaxes(range=[0, max(1, total.max()) * 1.18], title_text=None)
    return figura


def figura_pareto(tabela: pd.DataFrame, campo: str, total: int, titulo: str) -> go.Figure:
    """Pareto: barras (cor pelo volume) + linha de % acumulado (0–100%)."""
    categorias = tabela[campo].astype(str).tolist()
    valores = tabela["Defeitos"].astype(int).tolist()
    participacao = [v / total * 100 if total else 0 for v in valores]
    figura = go.Figure()
    figura.add_bar(
        x=categorias, y=valores, name="Defeitos",
        marker=dict(color=valores, colorscale=SEQUENCIAL, cmin=0, cmax=max(valores or [1])),
        text=valores, textposition="outside", cliponaxis=False,
        textfont=dict(color=TINTA, size=12), customdata=participacao,
        hovertemplate="%{x}<br>%{y} defeito(s) · %{customdata:.1f}% do total<extra></extra>",
    )
    figura.add_scatter(
        x=categorias, y=tabela["% acumulado"], yaxis="y2", name="% acumulado",
        mode="lines+markers+text", line=dict(color=OURO, width=2),
        marker=dict(size=8, color=OURO, line=dict(color=SUPERFICIE, width=2)),
        text=[f"{v:.0f}%" for v in tabela["% acumulado"]], textposition="top center",
        textfont=dict(color=TINTA_2, size=11),
        hovertemplate="%{x}<br>acumulado: %{y:.1f}%<extra></extra>",
    )
    figura.add_shape(type="line", xref="paper", x0=0, x1=1, yref="y2", y0=80, y1=80,
                     line=dict(color=TINTA_2, width=1, dash="dot"))
    _layout(figura, titulo, 380,
            yaxis2=dict(overlaying="y", side="right", range=[0, 112], ticksuffix="%",
                        showgrid=False, tickfont_color=TINTA_2, zeroline=False))
    figura.update_xaxes(tickvals=categorias, ticktext=[_abreviar(c) for c in categorias],
                        tickangle=-30, showgrid=False)
    figura.update_layout(yaxis=dict(range=[0, max(valores or [1]) * 1.2], title_text=None))
    return figura


def figura_barras(tabela: pd.DataFrame, campo: str, total: int, titulo: str) -> go.Figure:
    """Barras horizontais ordenadas com 'n (x,x%)' ao lado — sem precisar do eixo."""
    tabela = tabela.iloc[::-1]
    valores = tabela["Defeitos"].astype(int)
    rotulos = [f"{v} ({numero_br(v / total * 100 if total else 0)}%)" for v in valores]
    figura = go.Figure(go.Bar(
        x=valores, y=tabela[campo].astype(str), orientation="h", marker_color=AZUL,
        text=rotulos, textposition="outside", cliponaxis=False,
        textfont=dict(color=TINTA, size=12),
        hovertemplate="%{y}<br>%{text}<extra></extra>",
    ))
    _layout(figura, titulo, max(260, 30 * len(tabela) + 80), showlegend=False)
    figura.update_xaxes(visible=False, range=[0, max(valores.max() if len(valores) else 1, 1) * 1.38])
    figura.update_yaxes(showgrid=False, ticklabelstandoff=6)
    return figura


def figura_lollipop(tabela: pd.DataFrame) -> go.Figure:
    """Mediana × P90 (horas) por produto e turno."""
    dados = tabela.dropna(subset=["Mediana (h)"]).copy()
    dados["rotulo"] = dados["Produto"].astype(str) + " · " + dados["Turno"].astype(str)
    dados = dados.sort_values("P90 (h)")
    xs, ys = [], []
    for _, linha in dados.iterrows():
        xs += [linha["Mediana (h)"], linha["P90 (h)"], None]
        ys += [linha["rotulo"], linha["rotulo"], None]
    figura = go.Figure()
    figura.add_scatter(x=xs, y=ys, mode="lines", line=dict(color=EIXO, width=2),
                       hoverinfo="skip", showlegend=False)
    for coluna, nome, cor, lado in (("Mediana (h)", "Mediana", AZUL, "middle left"),
                                    ("P90 (h)", "P90 (9 em 10 detectados até)", LARANJA,
                                     "middle right")):
        figura.add_scatter(
            x=dados[coluna], y=dados["rotulo"], mode="markers+text", name=nome,
            marker=dict(size=12, color=cor, line=dict(color=SUPERFICIE, width=2)),
            text=[f"{numero_br(v)} h" for v in dados[coluna]], textposition=lado,
            textfont=dict(color=TINTA, size=12), cliponaxis=False,
            customdata=dados[["Com horário de montagem", "Cobertura"]].values,
            hovertemplate=(f"%{{y}}<br>{nome}: %{{x:.1f}} h<br>"
                           "%{customdata[0]} registro(s) com horário · cobertura %{customdata[1]}"
                           "<extra></extra>"),
        )
    maximo = float(dados["P90 (h)"].max()) if not dados.empty else 1.0
    _layout(figura, "Tempo até detecção — mediana × P90", max(280, 38 * len(dados) + 100))
    figura.update_xaxes(title_text="horas entre a montagem e o teste",
                        range=[-maximo * 0.12, maximo * 1.18])
    figura.update_yaxes(showgrid=False)
    return figura


def figura_calor(momentos: pd.Series, titulo: str) -> go.Figure:
    """Mapa de calor dia da semana × hora do dia."""
    validos = pd.to_datetime(momentos).dropna()
    tabela = pd.crosstab(validos.dt.dayofweek, validos.dt.hour).reindex(
        index=range(7), columns=range(24), fill_value=0)
    figura = go.Figure(go.Heatmap(
        z=tabela.values, x=[f"{h:02d}h" for h in range(24)], y=DIAS_SEMANA,
        colorscale=CALOR, xgap=2, ygap=2, zmin=0,
        colorbar=dict(thickness=10, outlinewidth=0, tickfont_color=TINTA_2),
        hovertemplate="%{y} · %{x}: %{z} defeito(s)<extra></extra>",
    ))
    _layout(figura, titulo, 320)
    figura.update_xaxes(showgrid=False, type="category")
    figura.update_yaxes(showgrid=False, autorange="reversed", type="category")
    return figura


__all__ = [
    "CONFIG", "cartoes_html", "cores_turno", "figura_barras", "figura_calor",
    "figura_diaria", "figura_lollipop", "figura_pareto", "numero_br",
]
