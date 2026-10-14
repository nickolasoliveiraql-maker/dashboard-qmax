import io
import re
import unicodedata

import openpyxl
import pandas as pd
import plotly.graph_objects as go
import streamlit as st

st.set_page_config(page_title="Gestão Q-MAX - Conectados com a Qualidade", layout="wide", page_icon="🎯")

MONTH_ORDER = {
    "JANEIRO": 1,
    "FEVEREIRO": 2,
    "MARCO": 3,
    "ABRIL": 4,
    "MAIO": 5,
    "JUNHO": 6,
    "JULHO": 7,
    "AGOSTO": 8,
    "SETEMBRO": 9,
    "OUTUBRO": 10,
    "NOVEMBRO": 11,
    "DEZEMBRO": 12,
}

st.markdown(
    """
    <style>
    :root {
        --qmax-navy: #172b43;
        --qmax-navy-light: #203a58;
        --qmax-gold: #e99a2b;
        --qmax-white: #f7f9fc;
    }
    .stApp {
        color: var(--qmax-white);
        background-color: var(--qmax-navy);
        background-image:
            radial-gradient(ellipse 68% 95% at 108% -8%, transparent 63%, rgba(233,154,43,.40) 63.2%, transparent 63.6%),
            radial-gradient(ellipse 70% 98% at 108% -8%, transparent 67%, rgba(233,154,43,.30) 67.2%, transparent 67.5%),
            radial-gradient(ellipse 72% 101% at 108% -8%, transparent 71%, rgba(233,154,43,.22) 71.2%, transparent 71.5%);
        background-attachment: fixed;
    }
    .stApp, .stApp p, .stApp label, .stApp h1, .stApp h2, .stApp h3,
    .stApp [data-testid="stCaptionContainer"], .stApp [data-testid="stMetricLabel"] {
        color: var(--qmax-white);
    }
    .block-container { padding-top: 1.3rem; padding-bottom: 2rem; }
    [data-testid="stSidebar"] {
        background-color: rgba(12, 28, 47, .92);
        border-right: 1px solid rgba(233, 154, 43, .25);
    }
    [data-testid="stFileUploader"] section {
        background-color: rgba(23, 43, 67, .8);
        border: 1px dashed var(--qmax-gold);
        border-radius: 0.8rem;
    }
    [data-testid="stFileUploader"] button {
        color: var(--qmax-white);
        border-color: var(--qmax-gold);
        background-color: rgba(233, 154, 43, .16);
    }
    [data-testid="stVerticalBlockBorderWrapper"] {
        background-color: rgba(23, 43, 67, .72);
        border-color: rgba(233, 154, 43, .45);
        border-radius: 1rem;
    }
    .welcome-hero {
        min-height: 22rem;
        padding: 2.2rem;
        border: 1px solid rgba(233, 154, 43, .5);
        border-radius: 1rem;
        background:
            radial-gradient(ellipse 80% 150% at 110% -25%, transparent 60%, rgba(233,154,43,.34) 60.2%, transparent 60.6%),
            radial-gradient(ellipse 82% 155% at 110% -25%, transparent 65%, rgba(233,154,43,.24) 65.2%, transparent 65.5%),
            linear-gradient(120deg, rgba(12, 28, 47, .94), rgba(23, 43, 67, .78));
        display: flex;
        flex-direction: column;
        justify-content: center;
    }
    .welcome-kicker {
        color: var(--qmax-gold);
        font-size: .82rem;
        font-weight: 750;
        letter-spacing: .16em;
        text-transform: uppercase;
    }
    .welcome-title {
        color: var(--qmax-white);
        font-size: clamp(2.1rem, 5vw, 3.7rem);
        font-weight: 800;
        line-height: 1.05;
        margin: .7rem 0;
        max-width: 12em;
    }
    .welcome-copy {
        color: rgba(247, 249, 252, .82);
        font-size: 1.05rem;
        max-width: 36rem;
    }
    .welcome-accent {
        width: 5rem;
        height: .25rem;
        background: var(--qmax-gold);
        border-radius: 999px;
        margin: 1.1rem 0;
    }
    .header-blue {
        background-color: rgba(12, 28, 47, .88); color: white; padding: 15px; text-align: center;
        font-size: 26px; font-weight: bold; border: 1px solid rgba(233, 154, 43, .5);
        border-radius: 8px; margin-bottom: 20px;
        text-transform: uppercase; letter-spacing: 1px;
    }
    .kpi-card {
        background-color: rgba(12, 28, 47, .88); padding: 20px; border-radius: 15px;
        box-shadow: 0px 8px 22px rgba(0, 0, 0, 0.18); border: 1px solid rgba(233, 154, 43, .28);
        text-align: center; min-height: 140px; display: flex; flex-direction: column; justify-content: center;
    }
    .kpi-title { font-size: 11px; font-weight: bold; margin-bottom: 10px; text-transform: uppercase; }
    .kpi-value { font-size: 36px; font-weight: bold; }
    .title-programado { color: #5dd69a; }
    .val-programado { color: #5dd69a; }
    .title-realizado { color: #82c7ff; }
    .val-realizado { color: #82c7ff; }
    .title-porcentagem { color: #ffc45c; }
    .val-porcentagem { color: #ffc45c; }
    .banner-critico {
        background-color: #fdf2f2; border: 1px solid #f8b4b4; padding: 10px 20px;
        border-radius: 6px; color: #9b1c1c; font-weight: bold; font-size: 13px;
        display: flex; justify-content: space-between; align-items: center; margin-top: 15px;
    }
    .chart-box-header {
        background-color: rgba(12, 28, 47, .92); color: white; font-size: 11px; font-weight: bold;
        text-align: center; padding: 4px; border-radius: 4px 4px 0 0; text-transform: uppercase;
        border: 1px solid rgba(233, 154, 43, .4);
    }
    .meta-box {
        background-color: rgba(12, 28, 47, .88); border: 1px dashed #e99a2b; padding: 8px;
        border-radius: 6px; text-align: center; margin-top: 10px;
    }
    div[data-baseweb="tab-list"] {
        gap: 0.65rem;
        border-bottom: 1px solid rgba(128, 128, 128, 0.25);
        padding: 0.35rem 0 0.7rem 0;
    }
    button[data-baseweb="tab"] {
        height: 2.8rem;
        padding: 0 1.25rem;
        color: var(--qmax-white);
        border: 1px solid rgba(233, 154, 43, 0.35);
        border-radius: 0.7rem;
        background-color: rgba(12, 28, 47, 0.72);
        font-weight: 650;
        transition: background-color 120ms ease, border-color 120ms ease;
    }
    button[data-baseweb="tab"]:hover {
        background-color: rgba(233, 154, 43, 0.14);
        border-color: #e99a2b;
    }
    button[data-baseweb="tab"][aria-selected="true"] {
        color: #172b43;
        background-color: #e99a2b;
        border-color: #e99a2b;
    }
    div[data-baseweb="tab-highlight"] {
        display: none;
    }
    </style>
    """,
    unsafe_allow_html=True,
)


def limpar_texto(valor):
    if pd.isna(valor):
        return ""
    texto = str(valor).strip()
    texto = unicodedata.normalize("NFKD", texto)
    return "".join(ch for ch in texto if not unicodedata.combining(ch)).upper()


def chave_coluna(valor):
    texto = limpar_texto(valor)
    texto = re.sub(r"[^A-Z0-9]+", " ", texto)
    return " ".join(texto.split())


def localizar_coluna(df, aliases, fallback_positions=None):
    lookup = {chave_coluna(col): col for col in df.columns}
    for alias in aliases:
        key = chave_coluna(alias)
        if key in lookup:
            return lookup[key]

    for col in df.columns:
        chave = chave_coluna(col)
        for alias in aliases:
            if chave_coluna(alias) in chave or chave in chave_coluna(alias):
                return col

    if fallback_positions:
        for pos in fallback_positions:
            if 0 <= pos < len(df.columns):
                return df.columns[pos]

    first_row = df.iloc[0].fillna("").astype(str) if not df.empty else pd.Series([])
    for idx, valor in enumerate(first_row):
        if chave_coluna(valor) in {chave_coluna(alias) for alias in aliases}:
            return df.columns[idx]

    raise KeyError(f"Coluna necessária não encontrada. Esperado um destes nomes: {aliases}")


def tentar_ler_conteudo_do_arquivo(file_uploader):
    file_uploader.seek(0)
    nome = str(file_uploader.name or "").lower()

    if nome.endswith((".csv", ".txt")):
        conteudo = file_uploader.getvalue()
        try:
            texto = conteudo.decode("utf-8-sig")
        except UnicodeDecodeError:
            texto = conteudo.decode("latin-1")
        linhas = texto.splitlines()
        if not linhas:
            raise ValueError("O arquivo carregado está vazio.")

        linhas_validas = []
        linhas_invalidas = 0
        header = None
        for linha in linhas:
            if not linha.strip():
                continue
            if header is None:
                header = linha
                linhas_validas.append(linha)
                continue
            if linha.startswith(",,,,"):
                continue
            colunas = [c.strip() for c in linha.split(",")]
            if len(colunas) < 2:
                linhas_invalidas += 1
                continue
            linhas_validas.append(linha)

        if len(linhas_validas) < 2:
            raise ValueError("Não foi possível localizar a tabela FORMS no arquivo CSV/TXT.")

        df = pd.read_csv(io.StringIO("\n".join(linhas_validas)))
        df.columns = [str(c).strip() for c in df.columns]
        return df, linhas_invalidas

    if nome.endswith(".xls") and not nome.endswith((".xlsx", ".xlsm")):
        raise ValueError(
            "O formato .xls não permite ignorar fórmulas com segurança. "
            "Salve a planilha como .xlsx ou .xlsm e carregue novamente."
        )

    if nome.endswith((".xlsx", ".xlsm")):
        file_uploader.seek(0)
        workbook = openpyxl.load_workbook(
            file_uploader,
            read_only=True,
            data_only=True,
        )
        try:
            planilha_forms = next(
                (sheet for sheet in workbook.sheetnames if chave_coluna(sheet) == "FORMS"),
                None,
            )
            if planilha_forms is None:
                raise ValueError("A aba FORMS não foi encontrada no arquivo Excel.")

            worksheet = workbook[planilha_forms]
            linhas = []
            for linha in worksheet.iter_rows():
                linhas.append([celula.value for celula in linha])
        finally:
            workbook.close()

        header_row = None
        for idx, valores in enumerate(linhas[:30]):
            normalizados = [chave_coluna(valor) for valor in valores]
            tem_nome = any("NOME" in valor for valor in normalizados)
            tem_registro = any("REGISTRO" in valor for valor in normalizados)
            tem_status = any("STATUS" in valor for valor in normalizados)
            tem_mes = any("MES" in valor for valor in normalizados)
            if tem_nome and tem_registro and (tem_status or tem_mes):
                header_row = idx
                break

        if header_row is None:
            raise ValueError("Não foi possível localizar o cabeçalho da aba FORMS.")

        cabecalhos = [
            str(valor).strip() if valor is not None else f"Unnamed: {idx}"
            for idx, valor in enumerate(linhas[header_row])
        ]
        df = pd.DataFrame(linhas[header_row + 1 :], columns=cabecalhos)

        if df.empty:
            raise ValueError("A planilha FORMS está vazia.")
        return df, 0

    raise ValueError("Formato de arquivo não suportado. Envie CSV, TXT ou Excel (.xlsx/.xlsm).")


def normalizar_mes(valor):
    texto = limpar_texto(valor)
    if not texto:
        return texto
    if texto in MONTH_ORDER:
        return texto
    base = texto.replace(" ", "")
    for mes in MONTH_ORDER:
        if base == mes.replace(" ", "") or texto.startswith(mes[:3]):
            return mes
    return texto


def construir_dataframe_forms(df_bruto):
    if df_bruto is None or df_bruto.empty:
        raise ValueError("Nenhum dado foi lido no arquivo carregado.")

    df = df_bruto.copy()
    df.columns = [str(col).strip() for col in df.columns]

    col_status = localizar_coluna(df, ["STATUS"], fallback_positions=[14, 15, 16])
    col_mes = localizar_coluna(df, ["MES", "MÊS"], fallback_positions=[5, 6, 7])
    col_setor = localizar_coluna(df, ["SETOR RESPONSAVEL PELA ACAO", "SETOR RESPONSAVEL PELA AÇÃO", "SETOR RESPONSAVEL PELA ACAO?", "SETOR RESPONSAVEL PELA AÇÃO?"], fallback_positions=[10, 11, 12])
    col_prazo = localizar_coluna(df, ["SITUACAO PRAZO", "SITUACAO PRAZO?", "SITUAÇÃO PRAZO", "SITUACAO"], fallback_positions=[14, 15])
    col_email = localizar_coluna(df, ["E MAIL", "E-MAIL", "EMAIL"], fallback_positions=[17, 18])

    for coluna in [col_status, col_mes, col_setor, col_prazo, col_email]:
        if coluna in df.columns:
            df[coluna] = df[coluna].fillna("").astype(str).str.strip()

    df[col_status] = df[col_status].apply(lambda x: limpar_texto(x))
    df[col_mes] = df[col_mes].apply(normalizar_mes)
    df[col_prazo] = df[col_prazo].apply(lambda x: limpar_texto(x))
    df[col_setor] = df[col_setor].apply(lambda x: str(x).strip())
    df[col_email] = df[col_email].apply(lambda x: str(x).strip())

    if df.empty:
        raise ValueError("A tabela FORMS foi carregada, mas não contém linhas válidas.")

    if not (df[col_status].astype(str).str.upper().str.contains("CONCLUIDO").any() or df[col_status].astype(str).str.upper().str.contains("ABERTO").any()):
        raise ValueError("Os dados carregados não parecem conter valores válidos em STATUS (Concluído/Aberto).")

    return df, {
        "status": col_status,
        "mes": col_mes,
        "setor": col_setor,
        "prazo": col_prazo,
        "email": col_email,
    }


with st.container(border=True):
    st.markdown(
        """
        <div class="welcome-hero">
            <div class="welcome-kicker">Gestão da qualidade · Q-MAX</div>
            <div class="welcome-title">Conectados com a Qualidade</div>
            <div class="welcome-accent"></div>
            <div class="welcome-copy">Acompanhe os indicadores, ações e resultados por mês em um só lugar.</div>
        </div>
        """,
        unsafe_allow_html=True,
    )
    arquivo_usuario = st.file_uploader(
        "Carregue a planilha de dados",
        type=["csv", "txt", "xlsx", "xlsm"],
        key="arquivo_forms",
    )

if arquivo_usuario is not None:
    try:
        df_bruto, linhas_invalidas = tentar_ler_conteudo_do_arquivo(arquivo_usuario)
        df_forms, colunas = construir_dataframe_forms(df_bruto)

        if linhas_invalidas > 0:
            st.warning(f"⚠️ {linhas_invalidas} linha(s) foram ignoradas por inconsistência de estrutura para garantir a apuração correta dos indicadores.")

        meta_base = 560
        meses_disponiveis = sorted(
            [
                mes
                for mes in df_forms[colunas["mes"]].dropna().unique().tolist()
                if str(mes).strip()
            ],
            key=lambda mes: MONTH_ORDER.get(normalizar_mes(mes), 999),
        )
        if not meses_disponiveis:
            raise ValueError("Não foi possível identificar o mês da ação no campo MÊS da planilha FORMS.")

        mes_atual = pd.Timestamp.today().strftime("%B").upper()
        mes_atual = {
            "JANUARY": "JANEIRO",
            "FEBRUARY": "FEVEREIRO",
            "MARCH": "MARÇO",
            "APRIL": "ABRIL",
            "MAY": "MAIO",
            "JUNE": "JUNHO",
            "JULY": "JULHO",
            "AUGUST": "AGOSTO",
            "SEPTEMBER": "SETEMBRO",
            "OCTOBER": "OUTUBRO",
            "NOVEMBER": "NOVEMBRO",
            "DECEMBER": "DEZEMBRO",
        }.get(mes_atual, mes_atual)
        mes_vigente = mes_atual if mes_atual in [normalizar_mes(m) for m in meses_disponiveis] else meses_disponiveis[0]

        seletor_mes_col, _ = st.columns([1, 2])
        with seletor_mes_col:
            mes_selecionado = st.selectbox(
                "📅 Mês de análise",
                meses_disponiveis,
                index=meses_disponiveis.index(mes_vigente)
                if mes_vigente in meses_disponiveis
                else 0,
                key="mes_analise_compartilhado",
            )

        tab_target, tab_vencidos = st.tabs(["🎯 Target Gerência outubro", "⚠️ Ações em Aberto e Vencidas"])

        with tab_target:
            target_mes_dinamico = st.number_input("Target Mensal (configurado manualmente)", min_value=1, value=meta_base, step=1)

            df_mes = df_forms[df_forms[colunas["mes"]] == mes_selecionado].copy()
            status_mes = df_mes[colunas["status"]].astype(str).str.upper().str.strip()
            total_realizado_mes = len(df_mes)
            total_aberto_mes = int((status_mes == "ABERTO").sum())
            total_lancamentos_mes = len(df_mes)
            total_status_nao_reconhecido = total_lancamentos_mes - int((status_mes == "CONCLUIDO").sum()) - total_aberto_mes
            porcentagem_realizado = (total_realizado_mes / target_mes_dinamico) if target_mes_dinamico > 0 else 0.0
            faltam_para_meta = max(0, target_mes_dinamico - total_realizado_mes)

            st.caption(
                f"Conferência da aba FORMS — {mes_selecionado}: {total_lancamentos_mes} lançamento(s) "
                f"= {total_realizado_mes} concluído(s) + {total_aberto_mes} aberto(s) "
                f"+ {total_status_nao_reconhecido} com status vazio ou não reconhecido."
            )
            if total_status_nao_reconhecido > 0:
                st.warning(
                    f"⚠️ {total_status_nao_reconhecido} lançamento(s) do mês não foram somados como "
                    "concluídos nem abertos porque o STATUS está vazio ou tem outro texto."
                )

            st.markdown("<div class='header-blue'>Conectados com a Qualidade</div>", unsafe_allow_html=True)
            col_esquerda, col_direita = st.columns([3, 1.5])

            with col_esquerda:
                card1, card2, card3 = st.columns(3)
                with card1:
                    st.markdown(f"<div class='kpi-card'><div class='kpi-title title-programado'>🎯 Total Programado Mês</div><div class='kpi-value val-programado'>{int(target_mes_dinamico)}</div></div>", unsafe_allow_html=True)
                with card2:
                    st.markdown(f"<div class='kpi-card'><div class='kpi-title title-realizado'>📋 Total Realizado Mês (qtd.)</div><div class='kpi-value val-realizado'>{total_realizado_mes}</div></div>", unsafe_allow_html=True)
                with card3:
                    st.markdown(f"<div class='kpi-card'><div class='kpi-title title-porcentagem'>📊 Total Realizado Mês (%)</div><div class='kpi-value val-porcentagem'>{int(porcentagem_realizado * 100)}%</div></div>", unsafe_allow_html=True)

                if (porcentagem_realizado * 100) < 80:
                    st.markdown("<div class='banner-critico'><span>⚠️ ATENÇÃO: DESEMPENHO CRÍTICO</span><span>Meta de atingimento: ≥ 80%</span></div>", unsafe_allow_html=True)
                else:
                    st.markdown("<div class='banner-critico' style='background-color:#e6f4ea; border-color:#b7e1cd; color:#137333;'><span>✅ DESEMPENHO DENTRO DA META</span><span>Meta de atingimento: ≥ 80%</span></div>", unsafe_allow_html=True)

                st.markdown("<br>", unsafe_allow_html=True)
                st.metric(label="📌 Ações em aberto", value=total_aberto_mes)

                historico_dados = df_forms[
                    df_forms[colunas["mes"]].astype(str).str.strip().ne("")
                ].copy()
                historico_dados["_mes_normalizado"] = historico_dados[colunas["mes"]].apply(normalizar_mes)
                status_historico = historico_dados[colunas["status"]].astype(str).str.upper().str.strip()
                prazo_historico = historico_dados[colunas["prazo"]].astype(str).str.upper().str.strip()
                historico_dados["_situacao"] = "Não classificado"
                historico_dados.loc[status_historico == "CONCLUIDO", "_situacao"] = "Concluído"
                historico_dados.loc[
                    (status_historico == "ABERTO") & (prazo_historico == "VENCIDO"),
                    "_situacao",
                ] = "Aberto e vencido"
                historico_dados.loc[
                    (status_historico == "ABERTO") & (prazo_historico == "NO PRAZO"),
                    "_situacao",
                ] = "Aberto no prazo"

                ordem_meses = sorted(
                    historico_dados["_mes_normalizado"].unique(),
                    key=lambda mes: MONTH_ORDER.get(mes, 999),
                )
                ordem_situacoes = ["Concluído", "Aberto e vencido", "Aberto no prazo"]
                historico_por_mes = (
                    historico_dados.groupby(["_mes_normalizado", "_situacao"])
                    .size()
                    .unstack(fill_value=0)
                    .reindex(index=ordem_meses, columns=ordem_situacoes, fill_value=0)
                )

                st.subheader("📈 Ações por mês e situação")
                historico_fig = go.Figure()
                cores_situacoes = {
                    "Concluído": "#00a65a",
                    "Aberto e vencido": "#d9534f",
                    "Aberto no prazo": "#f39c12",
                }
                for situacao in ordem_situacoes:
                    historico_fig.add_trace(
                        go.Bar(
                            name=situacao,
                            x=historico_por_mes.index,
                            y=historico_por_mes[situacao],
                            marker_color=cores_situacoes[situacao],
                            text=historico_por_mes[situacao],
                            textposition="outside",
                            cliponaxis=False,
                            hovertemplate=(
                                "Mês: %{x}<br>Situação: "
                                + situacao
                                + "<br>Quantidade: %{y}<extra></extra>"
                            ),
                        )
                    )
                historico_fig.update_layout(
                    barmode="group",
                    xaxis=dict(categoryorder="array", categoryarray=ordem_meses),
                    yaxis_title="Quantidade de ações",
                    legend_title="Situação",
                    paper_bgcolor="rgba(0,0,0,0)",
                    plot_bgcolor="rgba(0,0,0,0)",
                    font=dict(color="#f7f9fc"),
                    margin=dict(t=20, b=20, l=10, r=10),
                    height=400,
                )
                st.plotly_chart(historico_fig, use_container_width=True)
                total_nao_classificado = int((historico_dados["_situacao"] == "Não classificado").sum())
                if total_nao_classificado:
                    st.warning(
                        f"⚠️ {total_nao_classificado} lançamento(s) do histórico não entraram nas três "
                        "situações do gráfico porque o STATUS ou a situação do prazo não foi reconhecido."
                    )

            with col_direita:
                st.markdown("<div class='chart-box-header'>Desempenho do Mês</div>", unsafe_allow_html=True)
                fig_rosca = go.Figure(
                    data=[
                        go.Pie(
                            labels=["Atingimento", "Restante"],
                            values=[porcentagem_realizado, max(0.0, 1.0 - porcentagem_realizado)],
                            hole=0.75,
                            marker_colors=["#f39c12", "#e0e0e0"],
                            textinfo="none",
                            showlegend=False,
                        )
                    ]
                )
                fig_rosca.update_layout(
                    height=150,
                    margin=dict(t=0, b=0, l=0, r=0),
                    paper_bgcolor="rgba(0,0,0,0)",
                    plot_bgcolor="rgba(0,0,0,0)",
                    font=dict(color="#f7f9fc"),
                    annotations=[
                        dict(
                            text=f"<b>{int(porcentagem_realizado*100)}%</b><br><span style='font-size:10px;'>ATINGIMENTO</span>",
                            x=0.5,
                            y=0.5,
                            font_size=16,
                            showarrow=False,
                        )
                    ],
                )
                st.plotly_chart(fig_rosca, use_container_width=True)
                st.markdown(
                    f"<div class='meta-box'><span style='font-size:10px; font-weight:bold; color:#5f6368;'>FALTAM PARA A META</span><br><span style='font-size:22px; font-weight:bold; color:#d93025;'>{faltam_para_meta}</span></div>",
                    unsafe_allow_html=True,
                )

        with tab_vencidos:
            st.subheader(f"🔍 Ações abertas e vencidas por setor — {mes_selecionado}")
            df_mes_analise = df_forms[df_forms[colunas["mes"]] == mes_selecionado].copy()
            status_forms = df_mes_analise[colunas["status"]].astype(str).str.upper().str.strip()
            prazo_forms = df_mes_analise[colunas["prazo"]].astype(str).str.upper().str.strip()
            df_vencidos_abertos = df_mes_analise[
                (status_forms == "ABERTO")
                & (prazo_forms == "VENCIDO")
            ].copy()

            if len(df_vencidos_abertos) == 0:
                st.success("Nenhuma ação em aberto e vencida foi identificada na aba FORMS.")
                if not (prazo_forms == "VENCIDO").any():
                    st.warning(
                        f"Não foram encontrados valores VENCIDO na coluna P para {mes_selecionado}. "
                        "Confirme se o arquivo foi salvo no Excel para atualizar os resultados das fórmulas."
                    )
            else:
                setores_normalizados = df_vencidos_abertos[colunas["setor"]].apply(
                    lambda setor: " ".join(str(setor).split()).casefold() or "(Sem setor)"
                )
                df_vencidos_abertos = df_vencidos_abertos.assign(_setor_normalizado=setores_normalizados)
                df_agrupado_setor = (
                    df_vencidos_abertos.groupby("_setor_normalizado", as_index=False)
                    .agg(**{"Ações abertas e vencidas": (colunas["status"], "size")})
                )
                setor_original = (
                    df_vencidos_abertos.groupby("_setor_normalizado")[colunas["setor"]]
                    .first()
                    .to_dict()
                )
                df_agrupado_setor["Setor"] = df_agrupado_setor["_setor_normalizado"].map(
                    lambda setor: setor_original.get(setor, setor).strip() or "(Sem setor)"
                )
                email_enviado = df_vencidos_abertos[colunas["email"]].apply(
                    lambda valor: chave_coluna(valor) == "E MAIL ENVIADO"
                )
                email_enviado_por_setor = (
                    email_enviado.groupby(df_vencidos_abertos["_setor_normalizado"]).sum().to_dict()
                )
                df_agrupado_setor["% Notificado via E-mail"] = df_agrupado_setor.apply(
                    lambda linha: 100
                    * email_enviado_por_setor.get(linha["_setor_normalizado"], 0)
                    / linha["Ações abertas e vencidas"],
                    axis=1,
                )
                df_agrupado_setor = df_agrupado_setor.sort_values(
                    "Ações abertas e vencidas",
                    ascending=True,
                )
                total_vencidas = len(df_vencidos_abertos)
                total_email_enviado = int(email_enviado.sum())
                taxa_email_total = total_email_enviado / total_vencidas * 100
                metrica_total, metrica_email = st.columns(2)
                metrica_total.metric("Ações abertas e vencidas", total_vencidas)
                metrica_email.metric("% notificadas por e-mail", f"{taxa_email_total:.1f}%")

                fig_setores = go.Figure(
                    data=[
                        go.Bar(
                            x=df_agrupado_setor["Ações abertas e vencidas"],
                            y=df_agrupado_setor["Setor"],
                            orientation="h",
                            marker_color="#d9534f",
                            text=df_agrupado_setor["Ações abertas e vencidas"],
                            textposition="outside",
                            customdata=df_agrupado_setor["% Notificado via E-mail"],
                            hovertemplate=(
                                "Setor: %{y}<br>Ações abertas e vencidas: %{x}"
                                "<br>Notificadas por e-mail: %{customdata:.1f}%<extra></extra>"
                            ),
                        )
                    ]
                )
                fig_setores.update_layout(
                    title="Ações em aberto e vencidas por setor",
                    xaxis_title="Quantidade de ações",
                    yaxis_title="Setor",
                    paper_bgcolor="rgba(0,0,0,0)",
                    plot_bgcolor="rgba(0,0,0,0)",
                    font=dict(color="#f7f9fc"),
                    margin=dict(t=50, b=20, l=10, r=40),
                    height=max(350, 48 * len(df_agrupado_setor)),
                )
                st.plotly_chart(fig_setores, use_container_width=True)
                st.caption(
                    "Uma ação só é considerada notificada quando a célula da coluna R contém exatamente "
                    "“E-MAIL ENVIADO”; qualquer outro texto é desconsiderado."
                )

    except Exception as e:
        st.error(f"Erro ao processar dados do arquivo: {e}")
else:
    st.caption("Formatos aceitos: Excel (.xlsx, .xlsm), CSV ou TXT. Os indicadores são apurados a partir da aba FORMS.")
