"""Figuras e auxiliares visuais da Gestão de Calibração (só apresentação).

Cores de status reservadas (vencido/a vencer/no prazo) vêm de
``core.ui_feedback.STATUS_CORES``; contagens por categoria usam uma cor só
(a cor não codifica nada além da própria barra).
"""

from __future__ import annotations

from datetime import date
import json

import pandas as pd
import plotly.graph_objects as go

from core.ui_feedback import STATUS_CORES, STATUS_ROTULOS
from core.ui_kit import AZUL, CINZA, TINTA_2, estilizar_figura

ORDEM_STATUS = ("VENCIDO", "A VENCER", "NO PRAZO")
MESES_PASSADOS = 11
MESES_FUTUROS = 12

CATEGORIAS_CERTIFICADO = ("Aprovado", "Reprovado", "Revisão", "Não analisado")
CORES_CERTIFICADO = {
    "Aprovado": STATUS_CORES["NO PRAZO"],
    "Reprovado": STATUS_CORES["VENCIDO"],
    "Revisão": STATUS_CORES["A VENCER"],
    "Não analisado": CINZA,
}
ICONES_CERTIFICADO = {"Aprovado": "🟢", "Reprovado": "🔴", "Revisão": "🟡",
                      "Não analisado": "⚪"}


def _pct(valor: int, total: int) -> str:
    return f"{valor / total * 100:.1f}".replace(".", ",") if total else "0"


def figura_contagem(contagens: pd.DataFrame, coluna: str, titulo: str,
                    total: int | None = None, unidade: str = "equipamento(s)") -> go.Figure:
    """Barras horizontais de uma cor com rótulo ``n (x%)``; maior no topo."""
    total = total or int(contagens["Quantidade"].sum())
    dados = contagens.sort_values("Quantidade", ascending=True)
    figura = go.Figure(go.Bar(
        x=dados["Quantidade"], y=dados[coluna], orientation="h", marker_color=AZUL,
        text=[f"{n} ({_pct(n, total)}%)" for n in dados["Quantidade"]],
        textposition="outside", cliponaxis=False,
        hovertemplate="%{y}: %{x} " + unidade + "<extra></extra>",
    ))
    estilizar_figura(figura, titulo, max(260, 34 * len(dados) + 70), showlegend=False)
    figura.update_xaxes(visible=False, range=[0, dados["Quantidade"].max() * 1.35 or 1])
    figura.update_yaxes(automargin=True)
    return figura


def janela_meses(hoje: date) -> tuple[pd.Timestamp, pd.Timestamp]:
    mes_atual = pd.Timestamp(hoje).to_period("M").to_timestamp()
    return (mes_atual - pd.DateOffset(months=MESES_PASSADOS),
            mes_atual + pd.DateOffset(months=MESES_FUTUROS))


def figura_vencimentos(dataframe: pd.DataFrame, hoje: date) -> tuple[go.Figure, int]:
    """Barras empilhadas por mês da próxima calibração e status, numa janela
    de 11 meses para trás e 12 para frente; o mês atual fica destacado.
    Retorna a figura e quantos equipamentos ficaram fora da janela."""
    datas = pd.to_datetime(dataframe["Próxima Calibração"], errors="coerce")
    base = pd.DataFrame({"Mês": datas.dt.to_period("M").dt.to_timestamp(),
                         "Status": dataframe["Status Calibração"]}).dropna(subset=["Mês"])
    inicio, fim = janela_meses(hoje)
    dentro = base[(base["Mês"] >= inicio) & (base["Mês"] <= fim)]
    meses = pd.date_range(inicio, fim, freq="MS")
    tabela = (dentro.groupby(["Mês", "Status"]).size().unstack(fill_value=0)
              .reindex(meses, fill_value=0))
    figura = go.Figure()
    for status in ORDEM_STATUS:
        if status in tabela:
            figura.add_bar(
                x=tabela.index, y=tabela[status], name=STATUS_ROTULOS[status],
                marker_color=STATUS_CORES[status],
                hovertemplate="%{x|%m/%Y}: %{y} " + STATUS_ROTULOS[status].lower()
                + "<extra></extra>",
            )
    totais = tabela.sum(axis=1)
    figura.add_scatter(
        x=tabela.index, y=totais, mode="text", text=[str(int(t)) if t else "" for t in totais],
        textposition="top center", textfont=dict(color=TINTA_2, size=11),
        showlegend=False, hoverinfo="skip",
    )
    mes_atual = pd.Timestamp(hoje).to_period("M").to_timestamp()
    figura.add_vrect(
        x0=mes_atual - pd.Timedelta(days=15), x1=mes_atual + pd.Timedelta(days=15),
        fillcolor="rgba(233,154,43,.12)", line_width=0, layer="below",
        annotation_text="mês atual", annotation_position="top left",
        annotation_font=dict(color=TINTA_2, size=11),
    )
    estilizar_figura(figura, "Vencimentos por mês (próxima calibração)", 360,
                     barmode="stack")
    figura.update_xaxes(dtick="M1", tickformat="%m/%y")
    figura.update_yaxes(title_text="Equipamentos", rangemode="tozero")
    return figura, int(len(base) - len(dentro))


def categoria_certificado(resultado: object) -> str:
    texto = str(resultado or "").strip().casefold()
    if texto.startswith("aprovado"):
        return "Aprovado"
    if texto.startswith("reprovado"):
        return "Reprovado"
    if texto.startswith("revisão") or texto.startswith("revisao"):
        return "Revisão"
    return "Não analisado"


def resumo_certificados(listagem: pd.DataFrame) -> pd.DataFrame:
    """Uma linha por análise, com os campos do resultado em colunas."""
    colunas = ["id", "Data/Hora", "Certificado", "Identificação", "Equipamento",
               "Resultado", "Categoria", "Arquivo", "Analisado por"]
    if listagem.empty:
        return pd.DataFrame(columns=colunas)
    linhas = []
    for registro in listagem.to_dict("records"):
        try:
            resultado = (json.loads(registro.get("resultado_json") or "[]") or [{}])[0]
        except (TypeError, ValueError):
            resultado = {}
        linhas.append({
            "id": int(registro["id"]),
            "Data/Hora": pd.to_datetime(registro.get("Data/Hora"), errors="coerce"),
            "Certificado": str(resultado.get("Certificado") or ""),
            "Identificação": str(resultado.get("Identificação") or ""),
            "Equipamento": str(resultado.get("Equipamento") or ""),
            "Resultado": str(resultado.get("Resultado") or ""),
            "Categoria": categoria_certificado(resultado.get("Resultado")),
            "Arquivo": str(registro.get("Arquivo") or ""),
            "Analisado por": str(registro.get("Analisado por") or ""),
        })
    return pd.DataFrame(linhas, columns=colunas)


def figura_certificados_mes(resumo: pd.DataFrame) -> go.Figure:
    dados = resumo.dropna(subset=["Data/Hora"]).copy()
    dados["Mês"] = dados["Data/Hora"].dt.to_period("M").dt.to_timestamp()
    tabela = dados.groupby(["Mês", "Categoria"]).size().unstack(fill_value=0).sort_index()
    figura = go.Figure()
    for categoria in CATEGORIAS_CERTIFICADO:
        if categoria in tabela:
            figura.add_bar(x=tabela.index, y=tabela[categoria], name=categoria,
                           marker_color=CORES_CERTIFICADO[categoria],
                           hovertemplate="%{x|%m/%Y}: %{y} " + categoria.lower()
                           + "<extra></extra>")
    estilizar_figura(figura, "Análises de certificado por mês", 320, barmode="stack")
    figura.update_xaxes(dtick="M1", tickformat="%m/%y")
    figura.update_yaxes(title_text="Certificados", rangemode="tozero")
    return figura


__all__ = [
    "CATEGORIAS_CERTIFICADO", "ICONES_CERTIFICADO", "categoria_certificado",
    "figura_certificados_mes", "figura_contagem", "figura_vencimentos", "janela_meses",
    "resumo_certificados",
]
