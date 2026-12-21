"""Gantt das CNs: acúmulo de etapas abertas por semana e uma linha por CN.

Funções puras sobre a tabela de etapas de ``cn_management._dados_gantt_cns``
(CN, Etapa, Início, Prazo, Conclusão real, Status...).

Etapa aberta numa semana: já começou (cadastro ou prazo da etapa anterior) e
ainda não tinha sido concluída. Uma etapa atrasada fica aberta até a semana de
hoje; daí para a frente só conta o planejado, pois não se sabe quando fecha.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

import pandas as pd
import plotly.graph_objects as go
from plotly.subplots import make_subplots

from core.ui_feedback import STATUS_CORES, STATUS_ROTULOS
from core.ui_kit import AZUL, CINZA, OURO, SUPERFICIE, TINTA, TINTA_2, estilizar_figura

MESES = ["Jan", "Fev", "Mar", "Abr", "Mai", "Jun", "Jul", "Ago", "Set", "Out", "Nov", "Dez"]
STATUS_GANTT = ("CONCLUÍDO", "EM ANDAMENTO", "PENDENTE", "ATRASADO")
VERMELHO = STATUS_CORES["ATRASADO"]
MAX_CNS = 40
_DIA_MS = 24 * 60 * 60 * 1000
_ALTURA_CARGA = 190
_ALTURA_CN = 27


def segunda_feira(dia: date) -> date:
    return dia - timedelta(days=dia.weekday())


def rotulo_semana(semana: date) -> str:
    return f"{semana:%d/%m} a {semana + timedelta(days=6):%d/%m/%Y}"


def _com_periodo_aberto(tarefas: pd.DataFrame, hoje: date) -> pd.DataFrame:
    """Acrescenta ``_ini`` e ``_fim``: o período em que a etapa esteve aberta."""
    prazo = pd.to_datetime(tarefas["Prazo"])
    conclusao = pd.to_datetime(tarefas["Conclusão real"], errors="coerce")
    inicio = pd.to_datetime(tarefas["Início"])
    fim = conclusao.where(conclusao.notna(), prazo.clip(lower=pd.Timestamp(hoje)))
    return tarefas.assign(_ini=inicio.where(inicio <= fim, fim), _fim=fim, _prazo=prazo)


def etapas_da_semana(tarefas: pd.DataFrame, semana: date, hoje: date) -> pd.DataFrame:
    """Etapas abertas na semana (segunda a domingo), atrasadas primeiro. A
    coluna ``Em atraso`` vale para aquela semana, não para hoje."""
    base = _com_periodo_aberto(tarefas, hoje)
    inicio, fim = pd.Timestamp(semana), pd.Timestamp(semana + timedelta(days=6))
    abertas = base[(base["_ini"] <= fim) & (base["_fim"] >= inicio)]
    abertas = abertas.assign(**{"Em atraso": abertas["_fim"].clip(upper=fim) > abertas["_prazo"]})
    return (abertas.sort_values(["Em atraso", "Prazo", "CN"], ascending=[False, True, True])
            .drop(columns=["_ini", "_fim", "_prazo"]))


def carga_semanal(tarefas: pd.DataFrame, hoje: date) -> pd.DataFrame:
    """Quantas etapas estavam (ou estarão, pelo plano) abertas em cada semana."""
    colunas = ["Semana", "No prazo", "Em atraso", "Total"]
    if tarefas.empty:
        return pd.DataFrame(columns=colunas)
    base = _com_periodo_aberto(tarefas, hoje)
    semana, ultima = segunda_feira(base["_ini"].min().date()), base["_fim"].max().date()
    linhas = []
    while semana <= ultima:
        inicio, fim = pd.Timestamp(semana), pd.Timestamp(semana + timedelta(days=6))
        abertas = (base["_ini"] <= fim) & (base["_fim"] >= inicio)
        atrasadas = int((abertas & (base["_fim"].clip(upper=fim) > base["_prazo"])).sum())
        total = int(abertas.sum())
        linhas.append((semana, total - atrasadas, atrasadas, total))
        semana += timedelta(days=7)
    return pd.DataFrame(linhas, columns=colunas)


def resumo_cns(tarefas: pd.DataFrame, hoje: date) -> pd.DataFrame:
    """Uma linha por CN, a mais atrasada primeiro."""
    linhas = []
    for cn, etapas in tarefas.groupby("CN", sort=False):
        abertas = etapas[etapas["Conclusão real"].isna()]
        proximo = abertas["Prazo"].min() if not abertas.empty else None
        linhas.append({
            "CN": cn, "Concluídas": len(etapas) - len(abertas), "Etapas": len(etapas),
            "Aberta": not abertas.empty,
            "Atraso": max(0, (hoje - proximo).days) if proximo is not None else 0,
            "Prazo mais antigo": proximo,
            "Início": etapas["Início"].min(), "Fim": etapas["Prazo"].max(),
        })
    resumo = pd.DataFrame(linhas, columns=["CN", "Concluídas", "Etapas", "Aberta", "Atraso",
                                           "Prazo mais antigo", "Início", "Fim"])
    return resumo.sort_values(["Atraso", "Fim", "CN"], ascending=[False, True, True],
                              kind="stable", ignore_index=True)


def _eixo_meses(figura: go.Figure, inicio: date, fim: date) -> None:
    meses = pd.date_range(inicio.replace(day=1), fim, freq="MS")
    figura.update_xaxes(
        type="date", range=[inicio.isoformat(), fim.isoformat()], showgrid=True,
        tickvals=[m.date().isoformat() for m in meses],
        ticktext=[MESES[m.month - 1] + (f"<br>{m.year}" if m.month == 1 or i == 0 else "")
                  for i, m in enumerate(meses)],
    )


def _linha_hoje(figura: go.Figure, hoje: date, eixo: str) -> None:
    figura.add_shape(type="line", x0=hoje.isoformat(), x1=hoje.isoformat(), y0=0, y1=1,
                     xref=eixo, yref="paper", line=dict(color=TINTA, width=1.5, dash="dot"))
    figura.add_annotation(x=hoje.isoformat(), y=1, xref=eixo, yref="paper", text="Hoje",
                          showarrow=False, yanchor="bottom", font=dict(color=TINTA, size=12))


def _barras(etapas: pd.DataFrame, inicio: str, fim: str) -> dict[str, Any]:
    """base/x de barras horizontais num eixo de datas (duração em ms)."""
    ini, ate = pd.to_datetime(etapas[inicio]), pd.to_datetime(etapas[fim])
    return dict(base=ini.dt.strftime("%Y-%m-%d").tolist(),
                x=((ate - ini).dt.days * _DIA_MS).tolist(), orientation="h")


def figura_gantt(etapas: pd.DataFrame, resumo: pd.DataFrame, carga: pd.DataFrame,
                 hoje: date) -> go.Figure:
    """Em cima, etapas abertas por semana; embaixo, uma linha por CN de
    ``resumo``. Os dois compartilham o eixo do tempo. O ``customdata`` dos
    pontos é ("semana", data) ou ("cn", nome), para o clique."""
    altura_cns = _ALTURA_CN * len(resumo) + 20
    figura = make_subplots(
        rows=2, cols=1, shared_xaxes=True,
        vertical_spacing=48 / (_ALTURA_CARGA + altura_cns + 48),
        row_heights=[_ALTURA_CARGA, altura_cns],
    )
    # Carga semanal: empilhada por ``base``, porque o Gantt usa barras sobrepostas.
    meio = [(s + timedelta(days=3)).isoformat() for s in carga["Semana"]]
    dados = [("semana", s.isoformat(), rotulo_semana(s)) for s in carga["Semana"]]
    for nome, base, cor in (("No prazo", None, AZUL), ("Em atraso", carga["No prazo"], VERMELHO)):
        figura.add_bar(
            x=meio, y=carga[nome], base=base, width=5.6 * _DIA_MS, marker_color=cor,
            name=f"Abertas {nome.lower()}", customdata=dados,
            showlegend=nome == "No prazo",  # o vermelho já está na legenda como "Atrasado"
            text=[str(v) for v in carga[nome]], textposition="none",
            hovertemplate="Semana de %{customdata[2]}<br>%{text} " + nome.lower()
            + "<extra></extra>", row=1, col=1,
        )
    pico = int(carga["Total"].max()) if len(carga) else 0
    atual = segunda_feira(hoje)
    primeira_do_pico = carga.loc[carga["Total"] == pico, "Semana"].iloc[0] if pico else None
    figura.add_scatter(
        x=meio, y=carga["Total"], mode="text", textposition="top center", showlegend=False,
        text=[str(t) if t and s in (primeira_do_pico, atual) else ""
              for s, t in zip(carga["Semana"], carga["Total"])],
        textfont=dict(color=TINTA, size=13), hoverinfo="skip", cliponaxis=False, row=1, col=1,
    )

    rotulos = {r["CN"]: f"{r['CN']}  ·  {r['Concluídas']}/{r['Etapas']}"
               for r in resumo.to_dict("records")}
    visiveis = etapas[etapas["CN"].isin(rotulos)]
    for status in STATUS_GANTT:
        grupo = visiveis[visiveis["Status"] == status]
        if grupo.empty:
            continue
        rotulo = STATUS_ROTULOS[status]
        figura.add_bar(
            **_barras(grupo, "Início", "Prazo"), y=grupo["CN"].map(rotulos),
            name=rotulo, opacity=0.45 if status == "CONCLUÍDO" else 1,
            marker=dict(color=STATUS_CORES[status], line=dict(color=SUPERFICIE, width=1)),
            customdata=[("cn", l["CN"], l["Etapa"], l["Responsável"], f"{l['Início']:%d/%m/%Y}",
                         f"{l['Prazo']:%d/%m/%Y}",
                         "—" if pd.isna(l["Conclusão real"]) else f"{l['Conclusão real']:%d/%m/%Y}")
                        for l in grupo.to_dict("records")],
            hovertemplate="<b>%{customdata[1]}</b> · %{customdata[2]}<br>" + rotulo
            + "<br>%{customdata[4]} a %{customdata[5]}<br>Conclusão: %{customdata[6]}"
            "<br>%{customdata[3]}<extra></extra>", row=2, col=1,
        )
    # Fio vermelho: do prazo vencido mais antigo até hoje.
    atrasadas = resumo[resumo["Atraso"] > 0]
    if not atrasadas.empty:
        x, y = [], []
        for linha in atrasadas.to_dict("records"):
            x += [linha["Prazo mais antigo"].isoformat(), hoje.isoformat(), None]
            y += [rotulos[linha["CN"]]] * 2 + [None]
        figura.add_scatter(x=x, y=y, mode="lines", line=dict(color=VERMELHO, width=2),
                           name="Atraso até hoje", hoverinfo="skip",
                           row=2, col=1)

    estilizar_figura(figura, "Etapas abertas por semana",
                     _ALTURA_CARGA + altura_cns + 48 + 90, barmode="overlay",
                     hovermode="closest")
    inicio = min(resumo["Início"])
    fim = max(max(resumo["Fim"]), hoje) + timedelta(days=10)
    _eixo_meses(figura, segunda_feira(inicio) - timedelta(days=3), fim)
    figura.update_xaxes(showticklabels=True, row=1, col=1)
    figura.update_yaxes(rangemode="tozero", range=[0, max(pico * 1.22, 1)], row=1, col=1)
    figura.update_yaxes(categoryorder="array", categoryarray=list(rotulos.values()),
                        autorange="reversed", automargin=True, showgrid=False, row=2, col=1)
    figura.update_layout(barcornerradius=3, margin_t=64, margin_b=44,
                         legend_y=1 + 24 / (_ALTURA_CARGA + altura_cns))
    _linha_hoje(figura, hoje, "x2")
    return figura


def figura_cn(etapas: pd.DataFrame, cn: str, hoje: date) -> go.Figure:
    """Cronograma de uma CN: planejado, atraso e conclusão real por etapa."""
    conclusao = pd.to_datetime(etapas["Conclusão real"], errors="coerce")
    fim = conclusao.where(conclusao.notna(), pd.Timestamp(hoje))
    dados = etapas.assign(_real=fim)
    atrasadas = dados[dados["_real"] > pd.to_datetime(dados["Prazo"])]
    concluidas = dados[conclusao.notna()]
    figura = go.Figure(go.Bar(
        **_barras(dados, "Início", "Prazo"), y=dados["Etapa"], name="Planejado",
        marker_color=CINZA, opacity=0.7,
        customdata=[(f"{i:%d/%m/%Y}", f"{p:%d/%m/%Y}")
                    for i, p in zip(dados["Início"], dados["Prazo"])],
        hovertemplate="%{y}<br>Planejado: %{customdata[0]} a %{customdata[1]}<extra></extra>",
    ))
    if not atrasadas.empty:
        dias = (atrasadas["_real"] - pd.to_datetime(atrasadas["Prazo"])).dt.days
        figura.add_bar(
            **_barras(atrasadas, "Prazo", "_real"), y=atrasadas["Etapa"], name="Atraso",
            marker_color=VERMELHO, text=[f"\u2002\u2002{d} d" for d in dias], textposition="outside",
            textfont_color=TINTA_2, cliponaxis=False,
            hovertemplate="%{y}<br>%{text} de atraso<extra></extra>",
        )
    if not concluidas.empty:
        figura.add_scatter(
            x=concluidas["_real"].dt.strftime("%Y-%m-%d"), y=concluidas["Etapa"], mode="markers",
            name="Conclusão real", hovertemplate="%{y}<br>Concluída em %{x|%d/%m/%Y}<extra></extra>",
            marker=dict(symbol="diamond", size=10, color=OURO,
                        line=dict(color=SUPERFICIE, width=2)),
        )
    estilizar_figura(figura, f"Cronograma da {cn}", 32 * len(dados) + 140, barmode="overlay",
                     hovermode="closest")
    figura.update_layout(margin_b=44)
    limite = max(dados["_real"].max().date(), max(dados["Prazo"]))
    _eixo_meses(figura, min(dados["Início"]) - timedelta(days=4), limite + timedelta(days=12))
    figura.update_yaxes(categoryorder="array", categoryarray=dados["Etapa"].tolist(),
                        autorange="reversed", automargin=True, showgrid=False)
    if dados["Conclusão real"].isna().any():
        _linha_hoje(figura, hoje, "x")
    return figura


__all__ = [
    "MAX_CNS", "carga_semanal", "etapas_da_semana", "figura_cn", "figura_gantt",
    "resumo_cns", "rotulo_semana", "segunda_feira",
]
