import calendar
import unicodedata
from datetime import date

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from config.settings import MONTH_ORDER


def normalizar_texto_dashboard(valor):
    texto = "" if pd.isna(valor) else str(valor)
    return "".join(
        caractere
        for caractere in unicodedata.normalize("NFKD", texto)
        if not unicodedata.combining(caractere)
    ).strip().upper()


def calcular_situacao_prazo(dataframe, coluna_status, coluna_data_prazo, hoje=None):
    hoje = hoje or date.today()
    status = dataframe[coluna_status].map(normalizar_texto_dashboard)
    valores_prazo = dataframe[coluna_data_prazo]
    datas_iso = valores_prazo.astype(str).str.match(r"^\d{4}-\d{2}-\d{2}")
    prazos = pd.Series(pd.NaT, index=dataframe.index, dtype="datetime64[ns]")
    prazos.loc[datas_iso] = pd.to_datetime(
        valores_prazo.loc[datas_iso],
        errors="coerce",
        dayfirst=False,
    )
    prazos.loc[~datas_iso] = pd.to_datetime(
        valores_prazo.loc[~datas_iso],
        errors="coerce",
        dayfirst=True,
    )
    situacoes = pd.Series("Sem prazo", index=dataframe.index, dtype="object")
    situacoes.loc[status == "CONCLUIDO"] = "Concluída"
    abertas = status == "ABERTO"
    situacoes.loc[abertas & prazos.notna() & (prazos.dt.date < hoje)] = "Vencida"
    situacoes.loc[abertas & prazos.notna() & (prazos.dt.date >= hoje)] = "No prazo"
    return situacoes


def calcular_meta_esperada(meta_mensal, mes, hoje=None):
    hoje = hoje or date.today()
    mes_normalizado = normalizar_texto_dashboard(mes)
    numero_mes = MONTH_ORDER.get(mes_normalizado)
    if numero_mes is None:
        raise ValueError(f"Mês não reconhecido para cálculo da meta: {mes!r}.")

    if numero_mes < hoje.month:
        return float(meta_mensal)
    if numero_mes > hoje.month:
        return 0.0

    dias_no_mes = calendar.monthrange(hoje.year, numero_mes)[1]
    return float(meta_mensal) * hoje.day / dias_no_mes


def calcular_indicadores_acoes(
    dataframe,
    coluna_status,
    situacoes_prazo,
    meta_mensal,
    mes,
    hoje=None,
):
    hoje = hoje or date.today()
    status = dataframe[coluna_status].map(normalizar_texto_dashboard)
    concluidas = int((status == "CONCLUIDO").sum())
    abertas = status == "ABERTO"
    meta_esperada = calcular_meta_esperada(meta_mensal, mes, hoje)
    total_realizado = len(dataframe)

    return {
        "meta_total": float(meta_mensal),
        "total_realizado": total_realizado,
        "falta_para_meta": max(0, float(meta_mensal) - total_realizado),
        "percentual_atingimento": (
            total_realizado / float(meta_mensal) if meta_mensal else 0.0
        ),
        "concluidas": concluidas,
        "em_aberto": int(abertas.sum()),
        "vencidas": int((abertas & situacoes_prazo.eq("Vencida")).sum()),
        "no_prazo": int((abertas & situacoes_prazo.eq("No prazo")).sum()),
        "meta_esperada": meta_esperada,
        "diferenca_meta": total_realizado - meta_esperada,
    }


def exibir_painel_executivo_acoes(dataframe, colunas, meses_disponiveis):
    hoje = date.today()
    mes_vigente = next(
        (
            mes
            for mes in meses_disponiveis
            if MONTH_ORDER.get(normalizar_texto_dashboard(mes)) == hoje.month
        ),
        meses_disponiveis[0],
    )

    with st.sidebar.expander("Filtros do painel", expanded=False):
        mes_selecionado = st.selectbox(
            "Mês",
            meses_disponiveis,
            index=meses_disponiveis.index(mes_vigente),
            key="mes_analise_compartilhado",
        )
        gerente_selecionado = st.selectbox(
            "Gerente",
            ["Todos", *sorted(dataframe[colunas["gerente"]].dropna().unique())],
            key="filtro_gerente_acoes",
        )
        lider_selecionado = st.selectbox(
            "Líder",
            ["Todos", *sorted(dataframe[colunas["lider"]].dropna().unique())],
            key="filtro_lider_acoes",
        )
        turno_selecionado = st.selectbox(
            "Turno",
            ["Todos", *sorted(dataframe[colunas["turno"]].dropna().unique())],
            key="filtro_turno_acoes",
        )
        meta_mensal = st.number_input(
            "Meta mensal",
            min_value=1,
            value=560,
            step=1,
            key="meta_mensal_dashboard_acoes",
        )

    df_mes = dataframe[dataframe[colunas["mes"]] == mes_selecionado].copy()
    for coluna, selecao in (
        (colunas["gerente"], gerente_selecionado),
        (colunas["lider"], lider_selecionado),
        (colunas["turno"], turno_selecionado),
    ):
        if selecao != "Todos":
            df_mes = df_mes[df_mes[coluna] == selecao]

    df_mes["_situacao_prazo_dashboard"] = calcular_situacao_prazo(
        df_mes, colunas["status"], colunas["data_prazo"], hoje
    )
    situacoes = df_mes["_situacao_prazo_dashboard"]
    indicadores = calcular_indicadores_acoes(
        df_mes,
        colunas["status"],
        situacoes,
        meta_mensal,
        mes_selecionado,
        hoje,
    )
    acoes_sem_equipe = int(
        (
            df_mes[colunas["gerente"]].eq("(Não informado)")
            | df_mes[colunas["lider"]].eq("(Não informado)")
        ).sum()
    )

    with st.container():
        st.markdown(
            "<div class='header-blue'>Ações da Qualidade — visão executiva</div>",
            unsafe_allow_html=True,
        )
        if acoes_sem_equipe:
            st.warning(
                f"{acoes_sem_equipe} ação(ões) sem gerente ou líder associado. "
                "Confira se a aba MO está presente e atualizada no arquivo enviado."
            )
        kpi_labels = [
            ("Meta Total Mês", f"{indicadores['meta_total']:,.0f}"),
            ("Total Realizado", f"{indicadores['total_realizado']:,}"),
            ("Falta para Meta", f"{indicadores['falta_para_meta']:,.0f}"),
            ("Percentual de Atingimento", f"{indicadores['percentual_atingimento']:.1%}"),
            ("Concluídas", f"{indicadores['concluidas']:,}"),
            ("Em Aberto", f"{indicadores['em_aberto']:,}"),
            ("Vencidas", f"{indicadores['vencidas']:,}"),
            ("No Prazo", f"{indicadores['no_prazo']:,}"),
        ]
        colunas_kpi = st.columns(8)
        for coluna_kpi, (rotulo, valor) in zip(colunas_kpi, kpi_labels):
            coluna_kpi.metric(rotulo, valor)

        st.subheader("Progresso da meta mensal")
        atingimento = indicadores["percentual_atingimento"]
        st.progress(min(1.0, max(0.0, atingimento)))
        col_progresso, col_atual, col_esperada, col_diferenca = st.columns(4)
        col_progresso.caption(
            f"{atingimento:.1%} da meta — {indicadores['total_realizado']} de {meta_mensal} ações"
        )
        col_atual.metric("Meta Atual", f"{indicadores['total_realizado']:,}")
        col_esperada.metric("Meta Esperada", f"{indicadores['meta_esperada']:,.1f}")
        col_diferenca.metric(
            "Diferença para Meta",
            f"{indicadores['diferenca_meta']:+,.1f}",
            delta_color="normal" if indicadores["diferenca_meta"] >= 0 else "inverse",
        )
        if atingimento < 0.8:
            st.warning("Atingimento abaixo do patamar crítico de 80%.")
        else:
            st.success("Atingimento dentro do patamar de 80%.")

        st.subheader("Status das ações")
        colunas_status = st.columns(4)
        colunas_status[0].metric("Concluídas", indicadores["concluidas"])
        colunas_status[1].metric("Em aberto", indicadores["em_aberto"])
        colunas_status[2].metric("Vencidas", indicadores["vencidas"])
        colunas_status[3].metric("No prazo", indicadores["no_prazo"])
        status_normalizado = df_mes[colunas["status"]].map(normalizar_texto_dashboard)
        sem_prazo = int(((status_normalizado == "ABERTO") & (situacoes == "Sem prazo")).sum())
        if sem_prazo:
            st.caption(
                f"{sem_prazo} ação(ões) aberta(s) sem data de prazo informada "
                "não entram nas contagens de vencidas/no prazo."
            )
        status_nao_reconhecido = int(
            (~status_normalizado.isin(["CONCLUIDO", "ABERTO"])).sum()
        )
        if status_nao_reconhecido:
            st.warning(
                f"{status_nao_reconhecido} ação(ões) têm STATUS vazio ou não reconhecido."
            )

        st.subheader("Meta x Realizado")
        figura_meta = go.Figure(
            data=[
                go.Bar(
                    x=["Meta do mês", "Realizado"],
                    y=[meta_mensal, indicadores["total_realizado"]],
                    marker_color=["#64748b", "#0ea5e9"],
                    text=[f"{meta_mensal:,.0f}", f"{indicadores['total_realizado']:,}"],
                    textposition="outside",
                    cliponaxis=False,
                )
            ]
        )
        figura_meta.update_layout(
            height=270,
            margin=dict(t=20, b=15, l=15, r=15),
            paper_bgcolor="rgba(0,0,0,0)",
            plot_bgcolor="rgba(0,0,0,0)",
            yaxis_title="Quantidade de ações",
            showlegend=False,
        )
        st.plotly_chart(figura_meta, use_container_width=True)

        def exibir_ranking(coluna, titulo, chave):
            ranking = df_mes.copy()
            ranking["_status_normalizado"] = ranking[colunas["status"]].map(
                normalizar_texto_dashboard
            )
            ranking = (
                ranking.groupby(coluna, dropna=False)
                .agg(
                    Realizadas=(colunas["status"], "size"),
                    Concluidas=(
                        "_status_normalizado",
                        lambda serie: int((serie == "CONCLUIDO").sum()),
                    ),
                )
                .sort_values("Realizadas", ascending=False)
                .head(10)
                .reset_index()
                .rename(columns={coluna: titulo})
            )
            if ranking.empty:
                st.info(f"Não há ações para compor o ranking por {titulo.lower()}.")
                return
            figura = go.Figure(
                data=[
                    go.Bar(
                        x=ranking["Realizadas"],
                        y=ranking[titulo],
                        orientation="h",
                        marker_color="#2563eb",
                        text=ranking["Realizadas"],
                        textposition="outside",
                        customdata=ranking["Concluidas"],
                        hovertemplate=(
                            f"{titulo}: %{{y}}<br>Realizadas: %{{x}}"
                            "<br>Concluídas: %{customdata}<extra></extra>"
                        ),
                    )
                ]
            )
            figura.update_layout(
                height=max(260, 32 * len(ranking)),
                yaxis=dict(autorange="reversed"),
                xaxis_title="Ações realizadas",
                margin=dict(t=10, b=20, l=10, r=45),
                paper_bgcolor="rgba(0,0,0,0)",
                plot_bgcolor="rgba(0,0,0,0)",
            )
            st.plotly_chart(figura, use_container_width=True, key=chave)

        st.subheader("Ranking por Gerente")
        exibir_ranking(colunas["gerente"], "Gerente", "ranking_gerentes_acoes")
        st.subheader("Ranking por Líder")
        exibir_ranking(colunas["lider"], "Líder", "ranking_lideres_acoes")

    return mes_selecionado, df_mes, indicadores
