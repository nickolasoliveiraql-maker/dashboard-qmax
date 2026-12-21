"""Organograma Semanal: capacidade da equipe a partir da planilha enviada.

Leitura e cálculos vieram de app.py sem alteração. A planilha não é guardada:
o módulo será refeito sem Excel na Fase 2B.
"""

from __future__ import annotations

import logging
import zipfile

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from config.settings import MAX_SPREADSHEET_FILE_MB
from core.dashboard_imports import (
    ler_excel_bruto,
    letra_coluna_excel,
    validar_planilha_upload,
)
from core.text_utils import chave_coluna
from core.ui_feedback import exibir_erro_operacao

logger = logging.getLogger(__name__)



def construir_dataframe_organograma(arquivo):
    if arquivo is None:
        raise ValueError("Carregue a planilha do organograma semanal para visualizar o painel.")

    validar_planilha_upload(arquivo)
    nome = str(arquivo.name or "").lower()
    if nome.endswith((".xlsx", ".xlsm")):
        engine = "openpyxl"
    elif nome.endswith(".xlsb"):
        engine = "pyxlsb"
    else:
        raise ValueError("O organograma deve estar no formato .xlsx, .xlsm ou .xlsb.")

    workbook = ler_excel_bruto(arquivo, engine)
    linhas_brutas = None
    linha_cabecalho = None
    valores_cabecalho = None
    for nome_aba in workbook.sheet_names:
        candidato = workbook.parse(nome_aba, header=None)
        for idx, linha in candidato.iterrows():
            cabecalhos = [chave_coluna(valor) for valor in linha if pd.notna(valor)]
            if "ATIVIDADE" in cabecalhos and "HORAS" in cabecalhos:
                linhas_brutas = candidato.iloc[idx + 1 :]
                linha_cabecalho = int(idx) + 1
                valores_cabecalho = linha.tolist()
                break
        if linhas_brutas is not None:
            break
    workbook.close()

    if linhas_brutas is None:
        raise ValueError("Não foi encontrado cabeçalho com as colunas ATIVIDADE e HORAS.")

    diagnosticos_estrutura = []
    colunas_atividade = {1, 4, 7, 10, 13}
    colunas_horas = {2, 5, 8, 11, 14}
    atividade_encontrada = []
    horas_encontradas = []
    for indice, valor in enumerate(valores_cabecalho):
        cabecalho = chave_coluna(valor)
        if (
            cabecalho == "ATIVIDADE"
            and indice + 1 in colunas_atividade
            and indice + 1 < len(valores_cabecalho)
            and not chave_coluna(valores_cabecalho[indice + 1])
        ):
            # Cabeçalho mesclado (ex.: A7:B7): o Excel guarda o texto na
            # primeira célula, mas a atividade continua na coluna seguinte.
            indice += 1
        if cabecalho == "ATIVIDADE":
            atividade_encontrada.append(indice)
            if indice not in colunas_atividade:
                diagnosticos_estrutura.append(
                    {
                        "Localização": f"{letra_coluna_excel(indice)}{linha_cabecalho}",
                        "Esperado": "Atividade nos blocos semanais",
                        "Encontrado": str(valor),
                        "Diagnóstico": "cabeçalho deslocado; conferir coluna inserida ou movida",
                    }
                )
        elif cabecalho == "HORAS":
            horas_encontradas.append(indice)
            if indice not in colunas_horas:
                diagnosticos_estrutura.append(
                    {
                        "Localização": f"{letra_coluna_excel(indice)}{linha_cabecalho}",
                        "Esperado": "Horas nos blocos semanais",
                        "Encontrado": str(valor),
                        "Diagnóstico": "cabeçalho deslocado; conferir coluna inserida ou movida",
                    }
                )

    if not any(indice in colunas_atividade for indice in atividade_encontrada):
        diagnosticos_estrutura.append(
            {
                "Localização": "B",
                "Esperado": "Atividade",
                "Encontrado": ", ".join(
                    letra_coluna_excel(indice) for indice in atividade_encontrada
                ),
                "Diagnóstico": "nenhum cabeçalho de atividade está na posição esperada",
            }
        )
    if not any(indice in colunas_horas for indice in horas_encontradas):
        diagnosticos_estrutura.append(
            {
                "Localização": "C",
                "Esperado": "Horas",
                "Encontrado": ", ".join(
                    letra_coluna_excel(indice) for indice in horas_encontradas
                ),
                "Diagnóstico": "nenhum cabeçalho de horas está na posição esperada",
            }
        )
    if diagnosticos_estrutura:
        return None, 0, pd.DataFrame(diagnosticos_estrutura)

    dias_mapeamento = [
        ("Segunda", 1, 2, 3),
        ("Terça", 4, 5, 6),
        ("Quarta", 7, 8, 9),
        ("Quinta", 10, 11, 12),
        ("Sexta", 13, 14, 15),
    ]
    linhas_estruturadas = []
    responsaveis_nao_identificados = 0
    colunas_adicionais = {}
    for indice_coluna in range(16, len(valores_cabecalho)):
        valor_cabecalho = valores_cabecalho[indice_coluna]
        if pd.notna(valor_cabecalho) and str(valor_cabecalho).strip():
            localizacao = letra_coluna_excel(indice_coluna)
            colunas_adicionais[localizacao] = {
                "Localização": f"{localizacao}{linha_cabecalho}",
                "Esperado": "colunas utilizadas pelo modelo semanal",
                "Encontrado": str(valor_cabecalho),
                "Diagnóstico": "cabeçalho em coluna não utilizada pelo painel",
            }

    for indice_linha, linha in linhas_brutas.iterrows():
        primeira_coluna = str(linha.iloc[0]).strip().upper() if len(linha) else ""
        if "TOTAL" in primeira_coluna or "HORAS PREVISTAS" in primeira_coluna:
            break

        for indice_coluna in range(16, len(linha)):
            if pd.notna(linha.iloc[indice_coluna]) and str(linha.iloc[indice_coluna]).strip():
                localizacao = letra_coluna_excel(indice_coluna)
                colunas_adicionais.setdefault(
                    localizacao,
                    {
                        "Localização": f"{localizacao}{int(indice_linha) + 1}",
                        "Esperado": "colunas utilizadas pelo modelo semanal",
                        "Encontrado": str(linha.iloc[indice_coluna]),
                        "Diagnóstico": "conteúdo em coluna não utilizada pelo painel",
                    },
                )

        for dia, col_atividade, col_horas, col_responsavel in dias_mapeamento:
            if max(col_atividade, col_horas, col_responsavel) >= len(linha):
                continue

            atividade = linha.iloc[col_atividade]
            horas = linha.iloc[col_horas]
            responsavel = chave_coluna(linha.iloc[col_responsavel])
            if pd.isna(atividade) or not str(atividade).strip() or pd.isna(horas):
                continue

            try:
                horas_valor = float(str(horas).strip().replace(",", "."))
            except ValueError as erro:
                raise ValueError(
                    f"Valor de horas inválido para a atividade '{atividade}': '{horas}'."
                ) from erro

            tokens_responsavel = set(responsavel.split())
            ambos_responsaveis = responsavel == "NG" or (
                "N" in tokens_responsavel and "G" in tokens_responsavel
            )
            nickolas = ambos_responsaveis or "NICKOLAS" in tokens_responsavel or "N" in tokens_responsavel
            giovana = ambos_responsaveis or "GIOVANA" in tokens_responsavel or "G" in tokens_responsavel
            if nickolas and giovana:
                linhas_estruturadas.extend(
                    [
                        [str(atividade).strip(), horas_valor / 2, "Nickolas", dia],
                        [str(atividade).strip(), horas_valor / 2, "Giovana", dia],
                    ]
                )
            elif nickolas:
                linhas_estruturadas.append(
                    [str(atividade).strip(), horas_valor, "Nickolas", dia]
                )
            elif giovana:
                linhas_estruturadas.append(
                    [str(atividade).strip(), horas_valor, "Giovana", dia]
                )
            else:
                responsaveis_nao_identificados += 1

    if not linhas_estruturadas:
        raise ValueError("A planilha não contém atividades com horas e responsáveis reconhecidos.")

    df = pd.DataFrame(
        linhas_estruturadas,
        columns=["Atividade", "Horas", "Responsavel", "Dia_Semana"],
    )
    return df, responsaveis_nao_identificados, pd.DataFrame(colunas_adicionais.values())


def exibir_painel_organograma(arquivo):
    df_semana, responsaveis_nao_identificados, diagnosticos_estrutura = (
        construir_dataframe_organograma(arquivo)
    )
    with st.container(border=True):
        st.subheader("Validação do organograma semanal")
        if df_semana is None:
            st.error("✗ Estrutura semanal incompatível; o painel não foi calculado.")
            st.dataframe(
                diagnosticos_estrutura,
                hide_index=True,
                use_container_width=True,
            )
            return
        st.success("✓ Cabeçalhos dos blocos semanais encontrados")
        if diagnosticos_estrutura.empty:
            st.success("✓ Nenhuma coluna adicional detectada")
        else:
            st.warning(
                f"⚠️ {len(diagnosticos_estrutura)} conteúdo(s) em colunas não utilizadas"
            )
            with st.expander("Ver localização dos conteúdos adicionais"):
                st.dataframe(
                    diagnosticos_estrutura,
                    hide_index=True,
                    use_container_width=True,
                )
    if responsaveis_nao_identificados:
        st.warning(
            f"{responsaveis_nao_identificados} atividade(s) com horas foram ignoradas "
            "porque o responsável não foi reconhecido como Nickolas, Giovana ou ambos."
        )

    st.subheader("Planejamento Semanal — Capacidade Industrial")
    seletor_pessoa, seletor_dia = st.columns([1, 2])
    with seletor_pessoa:
        pessoa = st.selectbox(
            "Recurso",
            ["Equipe Total", "Giovana", "Nickolas"],
            key="organograma_pessoa",
        )
    with seletor_dia:
        dia = st.selectbox(
            "Janela temporal",
            ["Semana Completa", "Segunda", "Terça", "Quarta", "Quinta", "Sexta"],
            key="organograma_dia",
        )

    df_pessoa = df_semana.copy()
    if pessoa != "Equipe Total":
        df_pessoa = df_pessoa[df_pessoa["Responsavel"] == pessoa]
    df_grafico = df_pessoa.copy()
    capacidade = 80.0 if pessoa == "Equipe Total" else 40.0
    if dia != "Semana Completa":
        df_grafico = df_grafico[df_grafico["Dia_Semana"] == dia]
        capacidade = 16.0 if pessoa == "Equipe Total" else 8.0

    total_horas = df_grafico["Horas"].sum()
    percentual_ocupacao = total_horas / capacidade * 100 if capacidade else 0.0
    saldo = capacidade - total_horas
    total_atividades = df_grafico["Atividade"].nunique()
    maior_carga = df_grafico["Horas"].max() if not df_grafico.empty else 0.0

    metrica_horas, metrica_ocupacao, metrica_saldo, metrica_atividades, metrica_maior = st.columns(5)
    metrica_horas.metric("Carga calculada", f"{total_horas:.1f} h")
    metrica_ocupacao.metric("Taxa de ocupação", f"{percentual_ocupacao:.1f}%")
    metrica_saldo.metric("Saldo de capacidade", f"{saldo:+.1f} h")
    metrica_atividades.metric("Volumetria de tarefas", f"{total_atividades} itens")
    metrica_maior.metric("Maior carga única", f"{maior_carga:.1f} h")

    if pessoa == "Equipe Total":
        y_labels = ["Nickolas", "Giovana", "Equipe Total"]
        horas_por_recurso = [
            df_grafico.loc[df_grafico["Responsavel"] == "Nickolas", "Horas"].sum(),
            df_grafico.loc[df_grafico["Responsavel"] == "Giovana", "Horas"].sum(),
            total_horas,
        ]
    else:
        y_labels = [pessoa]
        horas_por_recurso = [total_horas]

    figura_barras = go.Figure(
        go.Bar(
            y=y_labels,
            x=horas_por_recurso,
            orientation="h",
            marker_color="#e99a2b",
            text=[f"{valor:.1f} h" if valor > 0 else "" for valor in horas_por_recurso],
            textposition="inside",
            textfont=dict(color="#172b43", size=12),
        )
    )
    figura_barras.add_shape(
        type="line",
        x0=capacidade,
        y0=-0.5,
        x1=capacidade,
        y1=len(y_labels) - 0.5,
        line=dict(color="#f7f9fc", width=2, dash="dash"),
    )
    figura_barras.update_layout(
        title="Carga de trabalho vs. meta de capacidade",
        xaxis_title="Horas acumuladas",
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)",
        font=dict(color="#f7f9fc"),
        xaxis=dict(gridcolor="rgba(247,249,252,.18)", zerolinecolor="rgba(247,249,252,.18)"),
        margin=dict(l=100, r=20, t=50, b=20),
        height=300,
        showlegend=False,
    )

    col_grafico_barras, col_grafico_dias = st.columns([3, 2])
    with col_grafico_barras:
        st.plotly_chart(figura_barras, width="stretch")
    with col_grafico_dias:
        ordem_dias = ["Segunda", "Terça", "Quarta", "Quinta", "Sexta"]
        horas_por_dia = (
            df_pessoa.groupby("Dia_Semana")["Horas"]
            .sum()
            .reindex(ordem_dias, fill_value=0)
        )
        figura_dias = go.Figure(
            go.Pie(
                labels=horas_por_dia.index,
                values=horas_por_dia.values,
                hole=0.4,
                marker=dict(colors=["#e99a2b", "#f2b95f", "#82c7ff", "#4f8fc8", "#203a58"]),
                textinfo="label+percent",
                textfont=dict(color="#f7f9fc", size=11),
            )
        )
        figura_dias.update_layout(
            title="Distribuição da carga por dia",
            paper_bgcolor="rgba(0,0,0,0)",
            plot_bgcolor="rgba(0,0,0,0)",
            font=dict(color="#f7f9fc"),
            height=300,
            margin=dict(l=20, r=20, t=50, b=20),
            showlegend=False,
        )
        st.plotly_chart(figura_dias, width="stretch")


def render_organograma() -> None:
    arquivo = st.file_uploader(
        "Carregue a planilha do organograma semanal",
        type=["xlsx", "xlsm", "xlsb"],
        max_upload_size=MAX_SPREADSHEET_FILE_MB,
        key="arquivo_organograma",
        help=(
            f"Limite de {MAX_SPREADSHEET_FILE_MB} MB; planilhas também são verificadas "
            "quanto a tamanho expandido, linhas, colunas e células."
        ),
    )
    if arquivo is None:
        st.caption("A planilha é lida na hora e não fica guardada: envie de novo a cada "
                   "consulta. Formatos aceitos: .xlsx, .xlsm e .xlsb.")
        return
    try:
        exibir_painel_organograma(arquivo)
    except (ValueError, KeyError, TypeError, OSError, ImportError, zipfile.BadZipFile) as erro:
        exibir_erro_operacao(logger, "Falha ao processar o organograma.",
                             "Erro ao processar a planilha do organograma", erro)


__all__ = ["construir_dataframe_organograma", "exibir_painel_organograma", "render_organograma"]
