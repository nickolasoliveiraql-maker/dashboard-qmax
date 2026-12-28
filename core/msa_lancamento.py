"""Lançamento de estudo de MSA com cálculo no sistema — ciclo M3.

O usuário digita (ou cola do Excel, Ctrl+V) as medições na grade do tipo do
item; o resultado aparece na hora, com as mesmas contas dos formulários
F01/F04/F05 (``core.msa_calculo``). A gravação refaz o cálculo no servidor
(``database.msa_store.lancar_estudo``). ``mostrar_resultado`` também exibe
os números de um estudo já gravado, com os gráficos de ``core.msa_graficos``.
"""

from __future__ import annotations

from datetime import date
from typing import Any, Callable, Mapping

import pandas as pd
import streamlit as st

from core.auth import TAMANHO_MINIMO_MOTIVO
from core.msa_calculo import (
    APROVADO,
    ATRIBUTO,
    BREAKPOINT,
    BREAKPOINT_MAXIMO,
    DECISAO_QUALIDADE,
    ESTABILIDADE,
    FORMULARIO_DO_TIPO,
    INACEITAVEL,
    LINEARIDADE,
    MARGINAL,
    MATRIZ_RISCO,
    NDC_MINIMO,
    OPERADORES,
    PECAS_ATRIBUTO,
    PENDENTE,
    REPROVADO,
    RESULTADOS,
    RR,
    SUBGRUPOS_MAXIMO,
    TENDENCIA,
    TOLERANCIA,
    VARIACAO_TOTAL,
    ACEITAVEL,
    calcular_estudo,
)
from core.msa_graficos import (
    figura_linearidade,
    figura_tendencia,
    figuras_estabilidade,
    figuras_rr,
)
from core.ui_kit import (
    CONFIG_PLOTLY, COR_BOM, COR_CRITICO, COR_OBSERVAR, colorir, kpis, material,
)

_ROTULO = {APROVADO: "Aprovado", REPROVADO: "Reprovado", PENDENTE: "Pendente",
           DECISAO_QUALIDADE: "Decisão da Qualidade"}
_METODOS = {TOLERANCIA: "Tolerância (liberação de produto)",
            VARIACAO_TOTAL: "Variação total do processo (melhoria)"}
_AVALIACOES = {BREAKPOINT: "Breakpoint (RPN do FMEA)", MATRIZ_RISCO: "Matriz de risco do FMEA"}
_COR_CLASSE = {ACEITAVEL: COR_BOM, MARGINAL: COR_OBSERVAR, INACEITAVEL: COR_CRITICO}
_COR_PONTO = {"Fora": COR_CRITICO, "Dentro": COR_BOM}


def _br(valor: Any, casas: int = 2) -> str:
    if valor is None:
        return "—"
    if isinstance(valor, float) and valor in (float("inf"), float("-inf")):
        return "∞"
    return f"{valor:.{casas}f}".replace(".", ",")


def _tom(resultado: str) -> str | None:
    return {APROVADO: "bom", REPROVADO: "alerta", PENDENTE: "atencao"}.get(resultado)


# ---------------------------------------------------------------------------
# Grades de digitação
# ---------------------------------------------------------------------------


def _celula(valor: Any) -> float | str | None:
    """Texto da grade → número (vírgula ou ponto decimal); o que não for número
    segue como texto e o cálculo aponta a célula."""
    if valor is None or (isinstance(valor, float) and pd.isna(valor)):
        return None
    texto = str(valor).strip()
    if not texto:
        return None
    try:
        return float(texto.replace(",", "."))
    except ValueError:
        return texto


def _grade(chave: str, linhas: list[str], colunas: list[str], *,
           altura: int | None = None) -> list[list[float | str | None]]:
    """Grade vazia (linhas × colunas) para digitar ou colar; devolve os valores
    por linha, ``None`` onde ficou em branco. Colunas de texto de propósito: a
    coluna numérica do Streamlit lê "1,23" colado do Excel em português como
    milhar."""
    vazia = pd.DataFrame("", index=linhas, columns=colunas)
    editada = st.data_editor(vazia, key=chave, width="stretch", num_rows="fixed",
                             column_config={c: st.column_config.TextColumn(c) for c in colunas},
                             **({"height": altura} if altura else {}))
    return [[_celula(v) for v in linha] for linha in editada.to_numpy().tolist()]


def _inteiros(linha: list[Any]) -> list[Any]:
    return [int(v) if isinstance(v, float) and v.is_integer() else v for v in linha]


def _entrada_rr(chave: str) -> dict[str, Any]:
    col_ops, col_rep, col_pec = st.columns(3)
    ops = col_ops.selectbox("Operadores", [3, 2], key=f"{chave}_ops")
    rep = col_rep.selectbox("Repetições", [3, 2], key=f"{chave}_rep")
    pecas = col_pec.selectbox("Peças", list(range(10, 1, -1)), key=f"{chave}_pec")
    col_usl, col_lsl = st.columns(2)
    usl = col_usl.text_input("LSE (USL)", key=f"{chave}_usl", placeholder="ex.: 1,0")
    lsl = col_lsl.text_input("LIE (LSL)", key=f"{chave}_lsl", placeholder="ex.: -1,0")
    col_met, col_ava = st.columns(2)
    metodo = col_met.radio("Base do cálculo", list(_METODOS), format_func=_METODOS.get,
                           key=f"{chave}_met")
    avaliacao = col_ava.radio("Zona de 10% a 30% de %GRR", list(_AVALIACOES),
                              format_func=_AVALIACOES.get, key=f"{chave}_ava")
    rpn, decisao = None, None
    if avaliacao == BREAKPOINT:
        rpn = st.text_input("RPN da característica no FMEA", key=f"{chave}_rpn",
                            help="Só é usado quando o %GRR fica entre 10% e 30%.")
    else:
        decisao = st.segmented_control(
            "Decisão pela matriz de risco (só vale com %GRR entre 10% e 30%)", list(RESULTADOS),
            format_func=_ROTULO.get, key=f"{chave}_mr")
    usados = OPERADORES[:ops]
    st.caption("Uma linha por operador e repetição, uma coluna por peça.")
    grade = _grade(f"{chave}_grade_{ops}_{rep}_{pecas}",
                   [f"{op} · {t}ª leitura" for op in usados for t in range(1, rep + 1)],
                   [f"Peça {p}" for p in range(1, pecas + 1)])
    medicoes = {op: grade[i * rep:(i + 1) * rep] for i, op in enumerate(usados)}
    return {"medicoes": medicoes, "usl": _celula(usl), "lsl": _celula(lsl), "metodo": metodo,
            "avaliacao": avaliacao, "rpn": _celula(rpn), "decisao_matriz_risco": decisao}


def _entrada_atributo(chave: str) -> dict[str, Any]:
    pecas = st.selectbox("Peças", sorted(PECAS_ATRIBUTO, reverse=True), key=f"{chave}_pec")
    st.caption("1 = passa (peça boa), 0 = falha. “Referência” é a condição conhecida da peça; "
               "cada operador avalia as peças 3 vezes.")
    colunas = ["Referência"] + [f"{op}{t}" for op in OPERADORES for t in (1, 2, 3)]
    grade = _grade(f"{chave}_grade_{pecas}", [f"Peça {p}" for p in range(1, pecas + 1)],
                   colunas, altura=420)
    por_coluna = [_inteiros(list(c)) for c in zip(*grade)]
    return {"referencia": por_coluna[0],
            "leituras": {op: por_coluna[1 + i * 3:4 + i * 3] for i, op in enumerate(OPERADORES)}}


def _entrada_tendencia(chave: str) -> dict[str, Any]:
    col_ref, col_usl, col_lsl = st.columns(3)
    referencia = col_ref.text_input("Valor de referência", key=f"{chave}_ref")
    usl = col_usl.text_input("LSE (USL)", key=f"{chave}_usl")
    lsl = col_lsl.text_input("LIE (LSL)", key=f"{chave}_lsl")
    st.caption("12 leituras da amostra de referência pelo mesmo operador.")
    grade = _grade(f"{chave}_grade", [f"Leitura {i}" for i in range(1, 13)], ["Valor"])
    return {"leituras": [linha[0] for linha in grade], "referencia": _celula(referencia),
            "usl": _celula(usl), "lsl": _celula(lsl)}


def _entrada_linearidade(chave: str) -> dict[str, Any]:
    st.caption("5 peças de referência cobrindo a faixa de uso, 12 leituras de cada.")
    colunas = st.columns(5)
    referencias = [_celula(c.text_input(f"Referência {j}", key=f"{chave}_ref{j}"))
                   for j, c in enumerate(colunas, start=1)]
    grade = _grade(f"{chave}_grade", [f"Leitura {i}" for i in range(1, 13)],
                   [f"Ref. {j}" for j in range(1, 6)])
    return {"referencias": referencias, "leituras": [list(c) for c in zip(*grade)]}


def _entrada_estabilidade(chave: str) -> dict[str, Any]:
    tamanho = st.selectbox("Leituras por subgrupo", [5, 4, 3], key=f"{chave}_tam")
    st.caption(f"Até {SUBGRUPOS_MAXIMO} subgrupos em ordem de tempo, da mesma amostra padrão; "
               "linhas em branco são ignoradas.")
    grade = _grade(f"{chave}_grade_{tamanho}",
                   [f"Subgrupo {g}" for g in range(1, SUBGRUPOS_MAXIMO + 1)],
                   [f"Leitura {i}" for i in range(1, tamanho + 1)], altura=420)
    return {"subgrupos": [linha for linha in grade if any(v is not None for v in linha)]}


_ENTRADAS: dict[str, Callable[[str], dict[str, Any]]] = {
    RR: _entrada_rr, ATRIBUTO: _entrada_atributo, TENDENCIA: _entrada_tendencia,
    LINEARIDADE: _entrada_linearidade, ESTABILIDADE: _entrada_estabilidade,
}


# ---------------------------------------------------------------------------
# Resultado
# ---------------------------------------------------------------------------


def _faixa(numeros: Mapping[str, Any]) -> None:
    resultado = numeros["resultado"]
    texto = f"**{_ROTULO.get(resultado, resultado)}** — {numeros['conclusao']}"
    if resultado == APROVADO:
        st.success(texto, icon=material("check_circle"))
    elif resultado == REPROVADO:
        st.error(texto, icon=material("cancel"))
    elif resultado == PENDENTE:
        st.warning(texto, icon=material("pending"))
    else:
        st.info(texto, icon=material("gavel"))


def _graficos(figuras: list, chave: str, *, lado_a_lado: bool = False) -> None:
    figuras = [f for f in figuras if f is not None]
    if not figuras:
        return
    colunas = st.columns(len(figuras)) if lado_a_lado and len(figuras) > 1 else None
    for i, figura in enumerate(figuras):
        destino = colunas[i] if colunas else st
        destino.plotly_chart(figura, width="stretch", config=CONFIG_PLOTLY,
                             key=f"{chave}_grafico_{i}")


def _resultado_rr(n: Mapping[str, Any], entrada: Mapping[str, Any] | None, chave: str) -> None:
    tom = _tom(n["resultado"])
    cartoes = [
        {"icone": material("percent"), "rotulo": "%GRR", "valor": f"{_br(n['pct_grr'], 1)}%",
         "contexto": f"EV {_br(n['pct_ev'], 1)}% · AV {_br(n['pct_av'], 1)}%", "tom": tom},
        {"icone": material("category"), "rotulo": "ndc", "valor": n["ndc_arredondado"],
         "contexto": f"{_br(n['ndc'], 2)} (mínimo {NDC_MINIMO})",
         "tom": "bom" if n["ndc_arredondado"] >= NDC_MINIMO else "alerta"},
        {"icone": material("straighten"), "rotulo": "%PV", "valor": f"{_br(n['pct_pv'], 1)}%",
         "contexto": "variação das peças"},
    ]
    if n.get("breakpoint") is not None:
        cartoes.append({"icone": material("speed"), "rotulo": "Breakpoint",
                        "valor": _br(n["breakpoint"], 1),
                        "contexto": f"RPN {_br(n['rpn'], 0)} · limite {_br(BREAKPOINT_MAXIMO, 1)}"})
    kpis(cartoes)
    _faixa(n)
    if n["amplitudes_fora"]:
        st.caption("Amplitudes acima do UCLr (operador + peça): " + ", ".join(n["amplitudes_fora"]))
    for alerta in n.get("alertas", []):
        st.caption(alerta)
    _graficos(figuras_rr(n, entrada), chave, lado_a_lado=True)
    tabela = pd.DataFrame({
        "Componente": ["Repetibilidade (EV)", "Reprodutibilidade (AV)", "R&R (GRR)",
                       "Peças (PV)", "Total (TV)"],
        "Desvio": [n["ev"], n["av"], n["grr"], n["pv"], n["tv"]],
        "% da variação total": [n["pct_ev"], n["pct_av"], n["pct_grr"], n["pct_pv"], 100.0],
    })
    st.dataframe(tabela, hide_index=True, width="stretch", column_config={
        "Desvio": st.column_config.NumberColumn(format="%.5f"),
        "% da variação total": st.column_config.NumberColumn(format="%.2f%%")})
    st.caption(f"R̄ {_br(n['r_barra'], 5)} · X̄diff {_br(n['x_diff'], 5)} · Rp {_br(n['r_peca'], 5)}"
               f" · UCLr {_br(n['ucl_r'], 5)} · {n['operadores']} operadores × "
               f"{n['repeticoes']} repetições × {n['pecas']} peças · base: "
               f"{_METODOS.get(n['metodo'], n['metodo']).lower()}")


def _resultado_atributo(n: Mapping[str, Any], entrada: Mapping[str, Any] | None,
                        chave: str) -> None:
    kpis([
        {"icone": material("inventory_2"), "rotulo": "Peças", "valor": n["pecas"],
         "contexto": f"{n['pecas_ruins']} ruim(ns) na referência"},
        {"icone": material("percent"), "rotulo": "Menor eficácia",
         "valor": f"{_br(min(n['eficacia'].values()), 1)}%", "contexto": "mínimo 80%",
         "tom": _tom(n["resultado"])},
    ])
    _faixa(n)
    tabela = pd.DataFrame([{
        "Operador": op, "Eficácia (%)": n["eficacia"][op], "Taxa de perda (%)": n["taxa_perda"][op],
        "Falso alarme (%)": n["taxa_falso_alarme"][op],
        "Kappa × referência": n["contra_referencia"][op]["kappa"],
        "Classificação": n["classificacao"][op],
    } for op in OPERADORES])
    formato = st.column_config.NumberColumn(format="%.2f")
    st.dataframe(colorir(tabela, {"Classificação": _COR_CLASSE}), hide_index=True,
                 width="stretch", column_config={c: formato for c in tabela.columns[1:5]})
    st.caption("Kappa entre operadores: " + " · ".join(
        f"{par} {_br(t['kappa'])}" for par, t in n["entre_operadores"].items())
        + " · limites: aceitável eficácia ≥ 90%, perda ≤ 2%, falso alarme ≤ 5%; "
          "marginal ≥ 80%, ≤ 5%, ≤ 10%.")


def _resultado_tendencia(n: Mapping[str, Any], entrada: Mapping[str, Any] | None,
                         chave: str) -> None:
    kpis([
        {"icone": material("adjust"), "rotulo": "Tendência", "valor": _br(n["tendencia"], 4),
         "contexto": f"média {_br(n['media'], 4)} · referência {_br(n['referencia'], 4)}",
         "tom": _tom(n["resultado"])},
        {"icone": material("swap_horiz"), "rotulo": "Intervalo de 95%",
         "valor": f"{_br(n['limite_inferior'], 4)} a {_br(n['limite_superior'], 4)}",
         "contexto": "deve conter o zero"},
        {"icone": material("percent"), "rotulo": "%EV", "valor": f"{_br(n['pct_ev'], 1)}%",
         "contexto": "máximo 30%"},
        {"icone": material("functions"), "rotulo": "t", "valor": _br(n["t"], 3),
         "contexto": f"crítico {_br(n['t_critico'], 3)} · σr {_br(n['sigma_repetibilidade'], 5)}"},
    ])
    _faixa(n)
    _graficos([figura_tendencia(n, entrada)], chave)


def _resultado_linearidade(n: Mapping[str, Any], entrada: Mapping[str, Any] | None,
                           chave: str) -> None:
    kpis([
        {"icone": material("trending_flat"), "rotulo": "Inclinação",
         "valor": _br(n["inclinacao"], 5), "contexto": f"|t| {_br(n['t_inclinacao'])}",
         "tom": _tom(n["resultado"])},
        {"icone": material("vertical_align_center"), "rotulo": "Intercepto",
         "valor": _br(n["intercepto"], 5), "contexto": f"|t| {_br(n['t_intercepto'])}"},
        {"icone": material("functions"), "rotulo": "R²", "valor": _br(n["r2"], 3),
         "contexto": f"t crítico {_br(n['t_critico'], 4)} · s {_br(n['s'], 5)}"},
    ])
    _faixa(n)
    _graficos([figura_linearidade(n, entrada)], chave)
    tabela = pd.DataFrame({
        "Referência": n["referencias"], "Tendência média": n["tendencia_media"],
        "Reta": n["reta"], "Banda inferior (95%)": n["banda_inferior"],
        "Banda superior (95%)": n["banda_superior"]})
    formato = st.column_config.NumberColumn(format="%.5f")
    st.dataframe(tabela, hide_index=True, width="stretch",
                 column_config={c: formato for c in tabela.columns})


def _resultado_estabilidade(n: Mapping[str, Any], entrada: Mapping[str, Any] | None,
                            chave: str) -> None:
    fora = set(n["medias_fora"]) | set(n["amplitudes_fora"])
    kpis([
        {"icone": material("adjust"), "rotulo": "X̿", "valor": _br(n["x_duas_barras"], 4),
         "contexto": f"LSC {_br(n['lsc_x'], 4)} · LIC {_br(n['lic_x'], 4)}"},
        {"icone": material("height"), "rotulo": "R̄", "valor": _br(n["r_barra"], 4),
         "contexto": f"LSC {_br(n['lsc_r'], 4)} · LIC 0"},
        {"icone": material("error"), "rotulo": "Fora de controle", "valor": len(fora),
         "contexto": f"de {len(n['medias'])} subgrupos", "tom": "alerta" if fora else "bom"},
    ])
    _faixa(n)
    _graficos(figuras_estabilidade(n), chave)
    tabela = pd.DataFrame({
        "Subgrupo": range(1, len(n["medias"]) + 1), "Média": n["medias"],
        "Amplitude": n["amplitudes"],
        "Situação": ["Fora" if g in fora else "Dentro" for g in range(1, len(n["medias"]) + 1)]})
    st.dataframe(colorir(tabela, {"Situação": _COR_PONTO}), hide_index=True, width="stretch",
                 column_config={"Média": st.column_config.NumberColumn(format="%.5f"),
                                "Amplitude": st.column_config.NumberColumn(format="%.5f")})
    st.caption(f"Tamanho do subgrupo {n['tamanho_subgrupo']} · desvio padrão "
               f"{_br(n['desvio_padrao'], 5)}. Sem número de aprovação no procedimento: a "
               "Autoridade da Qualidade decide.")


_RESULTADOS_TELA: dict[str, Callable[..., None]] = {
    RR: _resultado_rr, ATRIBUTO: _resultado_atributo, TENDENCIA: _resultado_tendencia,
    LINEARIDADE: _resultado_linearidade, ESTABILIDADE: _resultado_estabilidade,
}


def mostrar_resultado(tipo: str, numeros: Mapping[str, Any],
                      entrada: Mapping[str, Any] | None = None, *, chave: str = "msa") -> None:
    """Números e gráficos de um estudo (calculado agora ou gravado em
    ``numeros_json``); ``entrada`` são as medições (``medicoes_json``), que
    alguns gráficos usam."""
    _RESULTADOS_TELA[tipo](numeros, entrada, chave)


# ---------------------------------------------------------------------------
# Formulário
# ---------------------------------------------------------------------------


def _vazia(entrada: Any) -> bool:
    if isinstance(entrada, Mapping):
        return all(_vazia(v) for v in entrada.values())
    if isinstance(entrada, list):
        return all(_vazia(v) for v in entrada)
    return entrada is None


def _medidas(entrada: Mapping[str, Any]) -> dict[str, Any]:
    """Só as medições (para saber se o usuário já começou a digitar)."""
    return {k: v for k, v in entrada.items()
            if k not in ("metodo", "avaliacao", "decisao_matriz_risco")}


def formulario_lancamento(item: Mapping[str, Any], chave: str,
                          gravar: Callable[[dict[str, Any]], None]) -> None:
    tipo = item["tipo"]
    with st.expander("Lançar estudo com cálculo no sistema", icon=material("calculate")):
        st.caption(f"Digite ou cole do Excel (Ctrl+V) as medições do formulário "
                   f"EAGP_4-3_CS_07-{FORMULARIO_DO_TIPO[tipo]}. O sistema calcula com as mesmas "
                   "contas do formulário e as correções aprovadas, e grava medições e números.")
        col_data, col_rel = st.columns(2)
        quando = col_data.date_input("Data do estudo", value=None, max_value=date.today(),
                                     format="DD/MM/YYYY", key=f"msa_lan_data_{chave}")
        relatorio = col_rel.text_input("Nº do relatório", key=f"msa_lan_rel_{chave}",
                                       max_chars=40)
        entrada = _ENTRADAS[tipo](f"msa_lan_{chave}")
        numeros = None
        if _vazia(_medidas(entrada)):
            st.info("Preencha as medições para ver o cálculo.", icon=material("edit_note"))
        else:
            try:
                numeros = calcular_estudo(tipo, entrada).como_dict()
            except ValueError as erro:
                st.info(f"Falta completar: {erro}", icon=material("edit_note"))
        decisao = None
        manual = False
        if numeros is not None:
            mostrar_resultado(tipo, numeros, entrada, chave=f"msa_lan_{chave}")
            if numeros["resultado"] == DECISAO_QUALIDADE:
                decisao = st.segmented_control("Decisão da Autoridade da Qualidade",
                                               list(RESULTADOS), format_func=_ROTULO.get,
                                               key=f"msa_lan_dec_{chave}")
            manual = (numeros["resultado"] == DECISAO_QUALIDADE
                      or bool(numeros.get("decisao_manual")))
        observacao = st.text_area(
            "Justificativa da decisão (obrigatória)" if manual else "Observação (opcional)",
            key=f"msa_lan_obs_{chave}", max_chars=2000, height=68)
        pronto = (numeros is not None and numeros["resultado"] != PENDENTE
                  and quando is not None and bool(relatorio.strip())
                  and (numeros["resultado"] != DECISAO_QUALIDADE or decisao is not None)
                  and (not manual or len(observacao.strip()) >= TAMANHO_MINIMO_MOTIVO))
        if st.button("Gravar estudo", type="primary", key=f"msa_lan_btn_{chave}",
                     disabled=not pronto, icon=material("save")):
            gravar({"data": quando, "relatorio": relatorio, "observacao": observacao,
                    "entrada": entrada, "decisao": decisao})


__all__ = ["formulario_lancamento", "mostrar_resultado"]
