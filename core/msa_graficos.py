"""Gráficos dos estudos de MSA, como nos formulários F01/F05.

Uma escala por gráfico (cartas X̄ e R separadas). Cor dos operadores na
ordem fixa do SGQ (A azul, B laranja, C água) e também símbolo próprio, para
não depender só da cor; ponto fora de controle em vermelho com "×" e nome
na legenda. As funções recebem os números gravados (``numeros_json``) e, quando
o gráfico precisa das leituras individuais, a entrada (``medicoes_json``).
"""

from __future__ import annotations

from typing import Any, Mapping

import plotly.graph_objects as go

from core.ui_kit import AQUA, AZUL, CINZA, COR_CRITICO, LARANJA, TINTA_2, estilizar_figura

COR_OPERADOR = {"A": AZUL, "B": LARANJA, "C": AQUA}
SIMBOLO_OPERADOR = {"A": "circle", "B": "square", "C": "diamond"}
_FORA = dict(color=COR_CRITICO, size=13, symbol="x-thin-open", line=dict(width=3,
                                                                         color=COR_CRITICO))


def _br(valor: float, casas: int = 4) -> str:
    return f"{valor:.{casas}f}".replace(".", ",")


def _final(figura: go.Figure, titulo: str, altura: int = 320, **extra) -> go.Figure:
    estilizar_figura(figura, titulo, altura, **extra)
    # margem para os números dos eixos (o tema padrão é justo para barras)
    figura.update_layout(separators=",.", hovermode="closest",
                         margin=dict(l=64, r=16, t=50, b=52))
    figura.update_xaxes(automargin=True)
    figura.update_yaxes(automargin=True)
    return figura


def _espaco_rotulos(figura: go.Figure, pontos: int) -> None:
    """Folga à direita do último ponto para os rótulos dos limites não
    cobrirem o ponto (que pode ser justamente o fora de controle)."""
    figura.update_xaxes(range=[0.5, pontos + 0.5 + max(1.5, pontos * 0.12)],
                        tickmode="array", tickvals=list(range(1, pontos + 1)))


def _limite(figura: go.Figure, y: float, rotulo: str, *, tracejado: bool = True) -> None:
    """Linha horizontal de limite com o nome e o valor na ponta direita."""
    figura.add_hline(y=y, line=dict(color=CINZA if tracejado else TINTA_2, width=1.5,
                                    dash="dash" if tracejado else "solid"),
                     annotation=dict(text=f"{rotulo} {_br(y)}", font=dict(color=TINTA_2,
                                                                          size=12)),
                     annotation_position="top right")


def _fora(figura: go.Figure, x: list, y: list, nome: str = "Fora de controle") -> None:
    if x:
        figura.add_scatter(x=x, y=y, mode="markers", marker=_FORA, name=nome,
                           hovertemplate="%{x}: %{y:.5f} — " + nome.lower() + "<extra></extra>")


# ---------------------------------------------------------------------------
# F01 — R&R
# ---------------------------------------------------------------------------


def figuras_rr(n: Mapping[str, Any], entrada: Mapping[str, Any] | None) -> list[go.Figure]:
    """Carta de amplitudes (com UCLr) e, com as medições, médias por peça de
    cada operador."""
    pecas = list(range(1, n["pecas"] + 1))
    amplitudes = go.Figure()
    for op, valores in n["amplitudes"].items():
        amplitudes.add_scatter(
            x=pecas, y=valores, mode="lines+markers", name=f"Operador {op}",
            line=dict(color=COR_OPERADOR[op], width=2),
            marker=dict(size=9, symbol=SIMBOLO_OPERADOR[op], color=COR_OPERADOR[op],
                        line=dict(color="#ffffff", width=1)),
            hovertemplate=f"Operador {op}, peça %{{x}}: amplitude %{{y:.5f}}<extra></extra>")
    fora = [(int(c[1:]), n["amplitudes"][c[0]][int(c[1:]) - 1]) for c in n["amplitudes_fora"]]
    _fora(amplitudes, [p for p, _ in fora], [v for _, v in fora], "Acima do UCLr")
    _limite(amplitudes, n["ucl_r"], "UCLr")
    _limite(amplitudes, n["r_barra"], "R̄", tracejado=False)
    _final(amplitudes, "Amplitudes por peça (repetibilidade)")
    amplitudes.update_xaxes(title_text="Peça", dtick=1)
    _espaco_rotulos(amplitudes, len(pecas))
    amplitudes.update_yaxes(title_text="Amplitude", rangemode="tozero")

    medias = go.Figure()
    por_peca = _medias_por_peca(entrada)
    for op in n["amplitudes"]:
        valores = por_peca.get(op)
        if valores and len(valores) == len(pecas):
            medias.add_scatter(
                x=pecas, y=valores, mode="lines+markers", name=f"Operador {op}",
                line=dict(color=COR_OPERADOR[op], width=2),
                marker=dict(size=9, symbol=SIMBOLO_OPERADOR[op], color=COR_OPERADOR[op],
                            line=dict(color="#ffffff", width=1)),
                hovertemplate=f"Operador {op}, peça %{{x}}: média %{{y:.5f}}<extra></extra>")
    _final(medias, "Médias por peça e operador (reprodutibilidade)")
    medias.update_xaxes(title_text="Peça", dtick=1)
    medias.update_yaxes(title_text="Média das leituras")
    return [amplitudes, medias] if medias.data else [amplitudes]


def _medias_por_peca(entrada: Mapping[str, Any] | None) -> dict[str, list[float]]:
    """Média das repetições de cada operador por peça (das medições gravadas)."""
    medicoes = (entrada or {}).get("medicoes") or {}
    saida: dict[str, list[float]] = {}
    try:
        for op, repeticoes in medicoes.items():
            if repeticoes:
                saida[op] = [sum(float(r[p]) for r in repeticoes) / len(repeticoes)
                             for p in range(len(repeticoes[0]))]
    except (TypeError, ValueError, IndexError):
        return {}
    return saida


# ---------------------------------------------------------------------------
# F05 — tendência
# ---------------------------------------------------------------------------


def figura_tendencia(n: Mapping[str, Any], entrada: Mapping[str, Any] | None) -> go.Figure | None:
    """Histograma dos desvios (leitura − referência) com o zero e o intervalo
    de 95% da tendência."""
    try:
        desvios = [float(v) - n["referencia"] for v in (entrada or {}).get("leituras") or []]
    except (TypeError, ValueError):
        return None
    if not desvios:
        return None
    figura = go.Figure(go.Histogram(
        x=desvios, marker=dict(color=AZUL), name="Desvios", hovertemplate="Desvio %{x}: %{y} leitura(s)<extra></extra>"))
    # faixa = intervalo de 95% da tendência; o nome vai no título para não
    # disputar espaço com o rótulo da tendência, que fica no meio da faixa
    figura.add_vrect(x0=n["limite_inferior"], x1=n["limite_superior"], fillcolor=AZUL,
                     opacity=0.12, line_width=0)
    figura.add_vline(x=0, line=dict(color=TINTA_2, width=1.5),
                     annotation=dict(text="zero", font=dict(color=TINTA_2, size=12)),
                     annotation_position="top right")
    figura.add_vline(x=n["tendencia"], line=dict(color=CINZA, width=1.5, dash="dash"),
                     annotation=dict(text=f"tendência {_br(n['tendencia'])}",
                                     font=dict(color=TINTA_2, size=12), yshift=14),
                     annotation_position="top")
    _final(figura, "Desvios das 12 leituras — faixa: intervalo de 95% da tendência",
           showlegend=False)
    folga = max(abs(n["limite_superior"] - n["limite_inferior"]), 1e-9) * 0.4
    extremos = [*desvios, 0.0, n["limite_inferior"], n["limite_superior"]]
    figura.update_xaxes(title_text="Leitura − referência",
                        range=[min(extremos) - folga, max(extremos) + folga])
    figura.update_yaxes(title_text="Leituras", dtick=1)
    return figura


# ---------------------------------------------------------------------------
# F05 — linearidade
# ---------------------------------------------------------------------------


def figura_linearidade(n: Mapping[str, Any], entrada: Mapping[str, Any] | None) -> go.Figure:
    """Tendência × referência: leituras individuais, médias, reta ajustada e
    faixas de confiança de 95%; a linha do zero é a referência de aprovação."""
    refs = n["referencias"]
    figura = go.Figure()
    figura.add_scatter(x=refs, y=n["banda_superior"], mode="lines", name="Faixa de 95%",
                       line=dict(color=CINZA, width=1.5, dash="dash"),
                       hovertemplate="Ref. %{x}: faixa superior %{y:.5f}<extra></extra>")
    figura.add_scatter(x=refs, y=n["banda_inferior"], mode="lines", name="Faixa de 95%",
                       showlegend=False, line=dict(color=CINZA, width=1.5, dash="dash"),
                       hovertemplate="Ref. %{x}: faixa inferior %{y:.5f}<extra></extra>")
    try:
        leituras = (entrada or {}).get("leituras") or []
        pontos = [(r, float(v) - r) for r, linha in zip(refs, leituras) for v in linha]
    except (TypeError, ValueError):
        pontos = []
    if pontos:
        figura.add_scatter(x=[p[0] for p in pontos], y=[p[1] for p in pontos], mode="markers",
                           name="Leituras", marker=dict(color=CINZA, size=8, opacity=0.6),
                           hovertemplate="Ref. %{x}: tendência %{y:.5f}<extra></extra>")
    figura.add_scatter(x=refs, y=n["tendencia_media"], mode="markers", name="Tendência média",
                       marker=dict(color=AZUL, size=10, line=dict(color="#ffffff", width=1)),
                       hovertemplate="Ref. %{x}: tendência média %{y:.5f}<extra></extra>")
    figura.add_scatter(x=refs, y=n["reta"], mode="lines", name="Reta ajustada",
                       line=dict(color=AZUL, width=2),
                       hovertemplate="Ref. %{x}: reta %{y:.5f}<extra></extra>")
    figura.add_hline(y=0, line=dict(color=TINTA_2, width=1.5),
                     annotation=dict(text="tendência zero", font=dict(color=TINTA_2, size=12)),
                     annotation_position="bottom right")
    _final(figura, "Linearidade — tendência ao longo da faixa de uso", 400)
    # legenda embaixo: o título é longo e são 4 itens
    figura.update_layout(margin=dict(b=104), legend=dict(x=0, xanchor="left", y=-0.27,
                                                         yanchor="top"))
    figura.update_xaxes(title_text="Valor de referência")
    figura.update_yaxes(title_text="Tendência (leitura − referência)")
    return figura


# ---------------------------------------------------------------------------
# F05 — estabilidade
# ---------------------------------------------------------------------------


def figuras_estabilidade(n: Mapping[str, Any]) -> list[go.Figure]:
    """Cartas X̄ e R (uma escala cada), na ordem de tempo dos subgrupos."""
    grupos = list(range(1, len(n["medias"]) + 1))
    saida = []
    for titulo, valores, fora, limites, eixo in (
            ("Carta X̄ — médias dos subgrupos", n["medias"], n["medias_fora"],
             (("LSC", n["lsc_x"], True), ("X̿", n["x_duas_barras"], False),
              ("LIC", n["lic_x"], True)), "Média"),
            ("Carta R — amplitudes dos subgrupos", n["amplitudes"], n["amplitudes_fora"],
             (("LSC", n["lsc_r"], True), ("R̄", n["r_barra"], False)), "Amplitude")):
        figura = go.Figure(go.Scatter(
            x=grupos, y=valores, mode="lines+markers", name=eixo,
            line=dict(color=AZUL, width=2),
            marker=dict(size=8, color=AZUL, line=dict(color="#ffffff", width=1)),
            hovertemplate="Subgrupo %{x}: %{y:.5f}<extra></extra>"))
        _fora(figura, list(fora), [valores[g - 1] for g in fora])
        for rotulo, y, tracejado in limites:
            _limite(figura, y, rotulo, tracejado=tracejado)
        _final(figura, titulo, 300, showlegend=bool(fora))
        figura.update_xaxes(title_text="Subgrupo (ordem de tempo)", dtick=1)
        _espaco_rotulos(figura, len(grupos))
        figura.update_yaxes(title_text=eixo)
        saida.append(figura)
    return saida


__all__ = ["COR_OPERADOR", "figura_linearidade", "figura_tendencia", "figuras_estabilidade",
           "figuras_rr"]
