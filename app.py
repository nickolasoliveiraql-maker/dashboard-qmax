import io
import logging
import math
import re
import zipfile
from difflib import get_close_matches

import openpyxl
import pandas as pd
import plotly.graph_objects as go
import streamlit as st
from sqlalchemy.exc import SQLAlchemyError
from openpyxl.utils.exceptions import InvalidFileException

from config.settings import (
    MAX_SPREADSHEET_FILE_MB,
    MONTH_ORDER,
)
from core.auth import tem_permissao
from core.authentication import exigir_login, render_barra_lateral_usuario
from core.calibration_management import (
    render_gestao_calibracao,
)
from core.administration import render_administracao_global
from core.master_data_management import PAINEL_CADASTROS, render_cadastros_mestres
from core.qualidade_cartoes import PAINEL_CARTOES, render_cartoes
from core.ftq import PAINEL_FTQ, render_ftq
from core.ui_kit import CSS_GLOBAL, css_entrada_painel
from core.central_visual import Indicador, render_central
from core.marca import css_logo_cabecalho
from core.time_utils import agora_utc, converter_para_horario_local
from core.home_navigation import (
    DESTINOS_VALIDOS,
    GRUPOS_FERRAMENTAS,
    REDIRECIONAMENTOS,
    PAINEIS_POR_NOME,
)
from core.text_utils import chave_coluna, limpar_texto, normalizar_mes
from core.dashboard_imports import (
    tentar_ler_conteudo_do_arquivo,
    validar_planilha_upload,
)
from core.observability import medir_tempo
from core.ui_feedback import mensagem_erro_operacao
from core.import_validation import validar_duplicidade_colunas
from core.quality_actions_dashboard import (
    exibir_dashboard_operacional,
    exibir_relatorios_acoes,
    exibir_painel_target_gerencia,
    exibir_visao_executiva_acoes,
    ler_target_gerencia_excel,
)
from database.connection import carregar_dataframe, salvar_dataframe

st.set_page_config(page_title="Gestão avançada de indicadores da qualidade", layout="wide", page_icon="🎯")

logger = logging.getLogger(__name__)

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
    section[data-testid="stMain"] .block-container {
        padding-top: 5rem !important;
        padding-bottom: 2rem;
    }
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
    .hub-card {
        min-height: 7.2rem;
        padding: 1rem;
        border: 1px solid rgba(233, 154, 43, .42);
        border-radius: 1rem;
        background: linear-gradient(145deg, rgba(12, 28, 47, .92), rgba(32, 58, 88, .84));
        box-shadow: 0 8px 24px rgba(0, 0, 0, .18);
        display: flex;
        align-items: flex-start;
        gap: .9rem;
        transition: transform 160ms ease, border-color 160ms ease, box-shadow 160ms ease;
    }
    .hub-card:hover {
        transform: translateY(-3px);
        border-color: var(--qmax-gold);
        box-shadow: 0 0 22px rgba(233, 154, 43, .24);
    }
    .hub-icon { font-size: 1.8rem; line-height: 1; flex: 0 0 2.2rem; text-align: center; padding-top: .15rem; }
    .hub-content { flex: 1; min-width: 0; }
    .hub-title { color: var(--qmax-gold); font-size: 1.1rem; font-weight: 800; margin: 0 0 .35rem; }
    .hub-copy { color: rgba(247, 249, 252, .82); line-height: 1.4; }
    .hub-metrics { display: flex; flex-wrap: wrap; gap: .4rem 1rem; margin-top: .65rem; }
    .hub-metric { color: rgba(247, 249, 252, .94); font-size: .84rem; font-weight: 650; }
    @media (max-width: 640px) {
        .hub-card { min-height: 0; padding: .85rem; gap: .6rem; }
        .hub-icon { flex-basis: 1.8rem; font-size: 1.5rem; }
        .hub-title { font-size: 1rem; }
        .hub-copy { font-size: .9rem; }
    }
    div.stButton > button {
        border: 1px solid rgba(233, 154, 43, .65);
        background: rgba(233, 154, 43, .12);
        color: var(--qmax-white);
        font-weight: 700;
        transition: background 160ms ease, box-shadow 160ms ease;
        height: auto;
        min-height: 2.5rem;
        max-width: 100%;
        white-space: normal;
        line-height: 1.25;
    }
    div.stButton > button:hover {
        border-color: var(--qmax-gold);
        background: rgba(233, 154, 43, .24);
        box-shadow: 0 0 14px rgba(233, 154, 43, .22);
        color: var(--qmax-white);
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
st.markdown(CSS_GLOBAL + css_logo_cabecalho(), unsafe_allow_html=True)

# Portão único de login: sem sessão válida, a tela de login é exibida e a
# execução para aqui — nenhuma tela, indicador ou upload abaixo é alcançado.
usuario_logado = exigir_login()
render_barra_lateral_usuario(usuario_logado)

# Permissão necessária para enviar a planilha de cada painel (LEITOR só consulta).
PERMISSAO_UPLOAD_PAINEL = {
    "Dashboard Operacional": "acoes.importar",
    "Custos da não Qualidade": "custos.importar",
    "Organograma Semanal": "organograma.importar",
    "Target Gerência": "target.importar",
}


def pode_enviar_planilha(painel: str) -> bool:
    permissao = PERMISSAO_UPLOAD_PAINEL.get(painel)
    return permissao is not None and tem_permissao(usuario_logado, permissao)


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




def validar_colunas_forms(df):
    regras = {
        "A": "texto",
        "B": "registro",
        "G": "mes",
        "H": "numero",
        "L": "texto",
        "O": "texto",
        "P": "texto",
        "R": "texto",
    }
    meses_validos = set(MONTH_ORDER)
    suspeitas = []
    colunas_ausentes = []

    def valor_presente(valor):
        return not pd.isna(valor) and str(valor).strip() != ""

    def parece_numero(valor):
        if isinstance(valor, bool):
            return False
        if isinstance(valor, (int, float)):
            return pd.notna(valor)

        texto = str(valor).strip().replace("\u00a0", "").replace(" ", "")
        if not texto:
            return False
        if "," in texto and "." in texto:
            texto = texto.replace(".", "").replace(",", ".")
        elif "," in texto:
            texto = texto.replace(",", ".")
        try:
            return math.isfinite(float(texto))
        except ValueError:
            return False

    def problema_para_valor(tipo, valor):
        texto = str(valor).strip()
        if tipo == "mes":
            mes_informado = limpar_texto(valor).rstrip(".")
            meses_aceitos = meses_validos | {mes[:3] for mes in meses_validos}
            if mes_informado in meses_aceitos:
                return None
            sugestao = get_close_matches(
                mes_informado,
                sorted(meses_validos),
                n=1,
                cutoff=0.75,
            )
            if sugestao:
                return f"valor não corresponde a um mês válido; sugestão: {sugestao[0]}"
            return "valor não corresponde a um mês válido"
        if tipo == "numero":
            return None if parece_numero(valor) else "esperado um valor numérico"
        if tipo == "registro":
            if isinstance(valor, bool):
                return "registro deve conter somente números"
            if isinstance(valor, int):
                return None if valor >= 0 else "registro deve conter somente números"
            if isinstance(valor, float) and valor >= 0 and valor.is_integer():
                return None
            return None if texto.isdigit() else "registro deve conter somente números"
        if tipo == "texto" and re.search(r"\d", texto):
            return "contém números em uma coluna destinada a texto"
        return None

    for letra, tipo in regras.items():
        posicao = ord(letra) - ord("A")
        if posicao >= len(df.columns):
            colunas_ausentes.append(letra)
            continue

        nome_coluna = str(df.columns[posicao]).strip()
        for linha_origem, valor in df.iloc[:, posicao].items():
            if not valor_presente(valor):
                continue
            motivo = problema_para_valor(tipo, valor)
            if motivo:
                suspeitas.append(
                    {
                        "Linha": linha_origem,
                        "Coluna": f"{letra} — {nome_coluna}",
                        "Valor encontrado": str(valor),
                        "Verificação": motivo,
                    }
                )

    return pd.DataFrame(suspeitas), colunas_ausentes


def letra_coluna_excel(indice):
    letra = ""
    while indice >= 0:
        indice, resto = divmod(indice, 26)
        letra = chr(ord("A") + resto) + letra
        indice -= 1
    return letra


def diagnosticar_estrutura_forms(df):
    ancoras = [
        ("A", lambda nome: "NOME" in nome, "Nome"),
        ("B", lambda nome: "REGISTRO" in nome, "Registro"),
        ("G", lambda nome: "MES" in nome, "Mês"),
        (
            "L",
            lambda nome: "SETOR" in nome and "RESPONSAVEL" in nome,
            "Setor responsável",
        ),
        ("O", lambda nome: "STATUS" in nome, "Status"),
        (
            "P",
            lambda nome: "SITUACAO" in nome and ("PRAZO" in nome or nome == "SITUACAO"),
            "Situação do prazo",
        ),
        ("R", lambda nome: "EMAIL" in nome or "E MAIL" in nome, "E-mail"),
    ]
    cabecalhos = [chave_coluna(coluna) for coluna in df.columns]
    achados = []
    diagnosticos = []
    for coluna_esperada, reconhece, nome_campo in ancoras:
        indice_esperado = ord(coluna_esperada) - ord("A")
        correspondencias = [
            indice for indice, cabecalho in enumerate(cabecalhos) if reconhece(cabecalho)
        ]
        indice_encontrado = correspondencias[0] if len(correspondencias) == 1 else None
        achados.append(
            (indice_esperado, indice_encontrado, coluna_esperada, nome_campo)
        )
        if indice_encontrado is None:
            motivo = (
                "cabeçalho duplicado ou ambíguo"
                if len(correspondencias) > 1
                else "cabeçalho esperado não encontrado"
            )
            diagnosticos.append(
                {
                    "Localização": coluna_esperada,
                    "Esperado": nome_campo,
                    "Encontrado": (
                        ", ".join(
                            f"{letra_coluna_excel(indice)} ({df.columns[indice]})"
                            for indice in correspondencias
                        )
                        if correspondencias
                        else str(df.columns[indice_esperado])
                        if indice_esperado < len(df.columns)
                        else "(coluna ausente)"
                    ),
                    "Diagnóstico": motivo,
                }
            )
        elif indice_encontrado != indice_esperado:
            diagnosticos.append(
                {
                    "Localização": (
                        f"{coluna_esperada} → "
                        f"{letra_coluna_excel(indice_encontrado)}"
                    ),
                    "Esperado": nome_campo,
                    "Encontrado": str(df.columns[indice_encontrado]),
                    "Diagnóstico": "coluna deslocada em relação ao modelo",
                }
            )

    deslocadas = [item for item in achados if item[1] is not None and item[1] != item[0]]
    if deslocadas:
        primeira_deslocada = min(deslocadas, key=lambda item: item[0])
        anteriores_alinhadas = [
            item
            for item in achados
            if item[1] == item[0] and item[0] < primeira_deslocada[0]
        ]
        if anteriores_alinhadas:
            anterior = max(anteriores_alinhadas, key=lambda item: item[0])
            inicio_inspecao = anterior[0] + 1
        else:
            inicio_inspecao = 0
        diagnostico = (
            "possível coluna adicionada"
            if primeira_deslocada[1] > primeira_deslocada[0]
            else "possível coluna removida ou deslocada"
        )
        inicio_letra = letra_coluna_excel(inicio_inspecao)
        fim_letra = letra_coluna_excel(primeira_deslocada[0])
        encontrado = (
            f"{primeira_deslocada[3]} deslocada para "
            f"{letra_coluna_excel(primeira_deslocada[1])}"
        )
        diagnosticos.append(
            {
                "Localização": (
                    f"entre {inicio_letra} e {fim_letra} (revisar)"
                ),
                "Esperado": "continuidade do modelo",
                "Encontrado": encontrado,
                "Diagnóstico": diagnostico,
            }
        )

    return pd.DataFrame(diagnosticos)


def chave_registro(valor):
    if pd.isna(valor):
        return ""
    texto = str(valor).strip()
    if texto.endswith(".0") and texto[:-2].isdigit():
        return texto[:-2]
    return texto


def construir_mapa_equipe_excel(arquivo):
    nome = str(getattr(arquivo, "name", "") or "").lower()
    if not nome.endswith((".xlsx", ".xlsm")):
        return {}

    workbook = openpyxl.load_workbook(
        io.BytesIO(arquivo.getvalue()),
        read_only=True,
        data_only=True,
    )
    try:
        aba_mo = next(
            (sheet for sheet in workbook.sheetnames if chave_coluna(sheet) == "MO"),
            None,
        )
        if aba_mo is None:
            return {}

        worksheet = workbook[aba_mo]
        linhas = list(worksheet.iter_rows(values_only=True))
        linha_cabecalho = next(
            (
                indice
                for indice, linha in enumerate(linhas[:15])
                if "REGISTRO" in {chave_coluna(valor) for valor in linha if valor is not None}
            ),
            None,
        )
        if linha_cabecalho is None:
            raise ValueError("A aba MO foi encontrada, mas não contém o cabeçalho REGISTRO.")

        dataframe = pd.DataFrame(linhas[linha_cabecalho + 1 :], columns=linhas[linha_cabecalho])
        colunas = {
            "registro": localizar_coluna(dataframe, ["REGISTRO"]),
            "gerente": localizar_coluna(dataframe, ["SUPERVISOR", "GERENTE"]),
            "lider": localizar_coluna(dataframe, ["LIDER", "LÍDER"]),
            "turno": localizar_coluna(dataframe, ["TURNO"]),
        }
        mapa = {}
        for _, linha in dataframe.iterrows():
            registro = chave_registro(linha[colunas["registro"]])
            if not registro:
                continue
            mapa[registro] = {
                nome: "" if pd.isna(linha[coluna]) else str(linha[coluna]).strip()
                for nome, coluna in (
                    ("Gerente", colunas["gerente"]),
                    ("Líder", colunas["lider"]),
                    ("Turno", colunas["turno"]),
                )
            }
        return mapa
    finally:
        workbook.close()


def construir_dataframe_forms(df_bruto, mapa_equipe=None):
    if df_bruto is None or df_bruto.empty:
        raise ValueError("Nenhum dado foi lido no arquivo carregado.")

    df = df_bruto.copy()
    df.columns = [str(col).strip() for col in df.columns]

    col_status = localizar_coluna(df, ["STATUS"], fallback_positions=[14, 15, 16])
    col_mes = localizar_coluna(df, ["MES", "MÊS"], fallback_positions=[5, 6, 7])
    col_setor = localizar_coluna(df, ["SETOR RESPONSAVEL PELA ACAO", "SETOR RESPONSAVEL PELA AÇÃO", "SETOR RESPONSAVEL PELA ACAO?", "SETOR RESPONSAVEL PELA AÇÃO?"], fallback_positions=[10, 11, 12])
    col_prazo = localizar_coluna(df, ["SITUACAO PRAZO", "SITUACAO PRAZO?", "SITUAÇÃO PRAZO", "SITUACAO"], fallback_positions=[14, 15])
    col_email = localizar_coluna(df, ["E MAIL", "E-MAIL", "EMAIL"], fallback_positions=[17, 18])
    col_registro = localizar_coluna(df, ["REGISTRO"], fallback_positions=[1])
    try:
        col_data_prazo = localizar_coluna(
            df,
            ["PRAZO DA ACAO", "PRAZO DA AÇÃO", "DATA LIMITE"],
            fallback_positions=[13],
        )
    except KeyError:
        col_data_prazo = "_data_prazo_dashboard"
        df[col_data_prazo] = ""

    for coluna in [col_status, col_mes, col_setor, col_prazo, col_email]:
        if coluna in df.columns:
            df[coluna] = df[coluna].fillna("").astype(str).str.strip()

    df[col_status] = df[col_status].apply(lambda x: limpar_texto(x))
    df[col_mes] = df[col_mes].apply(normalizar_mes)
    df[col_prazo] = df[col_prazo].apply(lambda x: limpar_texto(x))
    df[col_setor] = df[col_setor].apply(lambda x: str(x).strip())
    df[col_email] = df[col_email].apply(lambda x: str(x).strip())

    mapa_equipe = mapa_equipe or {}
    colunas_diretas = {}
    for destino, aliases in (
        ("Gerente", ["GERENTE", "SUPERVISOR"]),
        ("Líder", ["LIDER", "LÍDER", "QUEM É O LIDER DESSA PESSOA"]),
        ("Turno", ["TURNO"]),
    ):
        try:
            colunas_diretas[destino] = localizar_coluna(df, aliases)
        except KeyError:
            colunas_diretas[destino] = None

    for destino in ("Gerente", "Líder", "Turno"):
        if colunas_diretas[destino] is None:
            df[destino] = ""
        else:
            df[destino] = df[colunas_diretas[destino]].fillna("").astype(str).str.strip()

    if mapa_equipe:
        equipe_por_registro = df[col_registro].map(
            lambda registro: mapa_equipe.get(chave_registro(registro), {})
        )
        for destino in ("Gerente", "Líder", "Turno"):
            valores_equipe = equipe_por_registro.map(
                lambda pessoa: pessoa.get(destino, "")
            )
            df[destino] = valores_equipe.where(
                valores_equipe.astype(str).str.strip().ne(""),
                df[destino],
            )

    for destino in ("Gerente", "Líder", "Turno"):
        df[destino] = df[destino].replace("", "(Não informado)")

    if df.empty:
        raise ValueError("A tabela FORMS foi carregada, mas não contém linhas válidas.")

    if not (df[col_status].astype(str).str.upper().str.contains("CONCLUIDO").any() or df[col_status].astype(str).str.upper().str.contains("ABERTO").any()):
        raise ValueError("Os dados carregados não parecem conter valores válidos em STATUS (Concluído/Aberto).")

    return df, {
        "status": col_status,
        "mes": col_mes,
        "setor": col_setor,
        "prazo": col_prazo,
        "data_prazo": col_data_prazo,
        "email": col_email,
        "registro": col_registro,
        "gerente": "Gerente",
        "lider": "Líder",
        "turno": "Turno",
    }


def ler_excel_bruto(arquivo, engine):
    conteudo = arquivo.getvalue()
    return pd.ExcelFile(io.BytesIO(conteudo), engine=engine)


def construir_dataframe_custos(arquivo):
    if arquivo is None:
        raise ValueError("Carregue a planilha de custos para visualizar o painel.")

    validar_planilha_upload(arquivo)
    nome = str(arquivo.name or "").lower()
    if not nome.endswith((".xlsx", ".xlsm")):
        raise ValueError("A planilha de custos deve estar no formato .xlsx ou .xlsm.")

    workbook = ler_excel_bruto(arquivo, "openpyxl")
    aliases = {
        "Projeto": ["PROJETO"],
        "Valor": ["VALOR"],
        "Período Serviço": ["PERIODO SERVICO", "PERIODO", "MES"],
        "EMPRESA": ["EMPRESA"],
        "CUSTO COM": ["CUSTO COM", "CUSTO"],
    }
    df = None

    for nome_aba in workbook.sheet_names:
        dados_sem_cabecalho = workbook.parse(nome_aba, header=None)
        linha_cabecalho = None
        for idx, linha in dados_sem_cabecalho.iterrows():
            cabecalhos = {chave_coluna(valor) for valor in linha if pd.notna(valor)}
            if "PROJETO" in cabecalhos and "VALOR" in cabecalhos:
                linha_cabecalho = idx
                break
        if linha_cabecalho is not None:
            df = workbook.parse(nome_aba, skiprows=linha_cabecalho)
            break

    workbook.close()
    if df is None or df.empty:
        raise ValueError("Não foi encontrado cabeçalho com as colunas Projeto e Valor.")

    colunas_encontradas = {}
    lookup = {chave_coluna(coluna): coluna for coluna in df.columns}
    for coluna_canonica, nomes in aliases.items():
        original = next(
            (lookup[chave_coluna(nome)] for nome in nomes if chave_coluna(nome) in lookup),
            None,
        )
        if original is None:
            raise ValueError(
                f"A planilha de custos precisa conter a coluna '{coluna_canonica}'."
            )
        colunas_encontradas[original] = coluna_canonica

    colunas_reconhecidas = set(colunas_encontradas)
    colunas_adicionais = [
        {
            "Localização": letra_coluna_excel(indice),
            "Cabeçalho encontrado": str(coluna),
            "Diagnóstico": "coluna não utilizada pelo painel",
        }
        for indice, coluna in enumerate(df.columns)
        if coluna not in colunas_reconhecidas
    ]
    df = df.rename(columns=colunas_encontradas)
    df = df[list(aliases)].copy()
    df = df.dropna(how="all")

    def converter_valor(valor):
        if pd.isna(valor):
            return float("nan")
        if isinstance(valor, (int, float)):
            return float(valor)

        texto = str(valor).strip().replace("R$", "").replace("\u00a0", "").replace(" ", "")
        if not texto:
            return float("nan")
        if "," in texto:
            texto = texto.replace(".", "").replace(",", ".")
        try:
            return float(texto)
        except ValueError as erro:
            raise ValueError(
                f"Valor monetário inválido na planilha de custos: '{valor}'."
            ) from erro

    df["Valor"] = df["Valor"].apply(converter_valor)
    df = df.dropna(subset=["Projeto", "Valor"])
    if df.empty:
        raise ValueError("A planilha de custos não contém lançamentos válidos.")

    for coluna in ["Projeto", "Período Serviço", "EMPRESA", "CUSTO COM"]:
        df[coluna] = df[coluna].fillna("").astype(str).str.strip()

    return df, pd.DataFrame(colunas_adicionais)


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


def formatar_reais(valor):
    formatado = f"{valor:,.2f}"
    return "R$ " + formatado.replace(",", "X").replace(".", ",").replace("X", ".")


def invalidar_cache_dados() -> None:
    carregar_dataframe_cacheado.clear()
    _carregar_indicadores_central.clear()
    st.session_state.pop("_cache_analise_pdf_inicial", None)
    st.session_state.pop("_cache_analise_pdf_final", None)


def salvar_upload_se_necessario(arquivo, tabela, dataframe):
    quantidade = salvar_dataframe(
        tabela, dataframe, arquivo.name, usuario_logado["email"]
    )
    if quantidade:
        invalidar_cache_dados()
    return quantidade > 0


@st.cache_data(ttl=30, show_spinner=False)
def carregar_dataframe_cacheado(tabela):
    return carregar_dataframe(tabela).copy()


def exibir_painel_custos(df_custos, colunas_adicionais=None):
    colunas_adicionais = (
        colunas_adicionais
        if colunas_adicionais is not None
        else pd.DataFrame()
    )
    with st.container(border=True):
        st.subheader("Histórico de custos da qualidade")
        st.success(f"✓ {len(df_custos)} lançamento(s) carregado(s) do banco de dados")
        if colunas_adicionais.empty:
            st.success("✓ Nenhuma coluna adicional detectada")
        else:
            st.warning(
                f"⚠️ {len(colunas_adicionais)} coluna(s) fora do modelo; "
                "não são utilizadas pelo painel."
            )
            with st.expander("Ver localização das colunas adicionais"):
                st.dataframe(
                    colunas_adicionais,
                    hide_index=True,
                    use_container_width=True,
                )
    st.subheader("Custos da não Qualidade Cliente")
    filtro_empresa, filtro_periodo, filtro_custo = st.columns(3)

    with filtro_empresa:
        empresa = st.selectbox(
            "Empresa",
            ["Todos"] + sorted(df_custos["EMPRESA"].replace("", "(Sem empresa)").unique()),
            key="custos_empresa",
        )
    with filtro_periodo:
        periodo = st.selectbox(
            "Período Serviço",
            ["Todos"]
            + sorted(df_custos["Período Serviço"].replace("", "(Sem período)").unique()),
            key="custos_periodo",
        )
    with filtro_custo:
        tipo_custo = st.selectbox(
            "Custo com",
            ["Todos"] + sorted(df_custos["CUSTO COM"].replace("", "(Sem tipo)").unique()),
            key="custos_tipo",
        )

    df_filtrado = df_custos.copy()
    for coluna, valor in [
        ("EMPRESA", empresa),
        ("Período Serviço", periodo),
        ("CUSTO COM", tipo_custo),
    ]:
        if valor != "Todos":
            valor_real = "" if valor.startswith("(Sem ") else valor
            df_filtrado = df_filtrado[df_filtrado[coluna] == valor_real]

    maior_custo = df_filtrado["Valor"].max() if not df_filtrado.empty else 0.0
    metrica_total, metrica_registros, metrica_maior = st.columns(3)
    metrica_total.metric("Custo total acumulado", formatar_reais(df_filtrado["Valor"].sum()))
    metrica_registros.metric("Ocorrências / lançamentos", f"{len(df_filtrado)} itens")
    metrica_maior.metric("Maior despesa registrada", formatar_reais(maior_custo))

    if df_filtrado.empty:
        st.info("Não há lançamentos para os filtros selecionados.")
        return

    por_projeto = (
        df_filtrado.groupby("Projeto", as_index=False)["Valor"]
        .sum()
        .sort_values("Valor", ascending=True)
    )
    figura = go.Figure(
        go.Bar(
            y=por_projeto["Projeto"],
            x=por_projeto["Valor"],
            orientation="h",
            marker_color="#e99a2b",
            text=[formatar_reais(valor) for valor in por_projeto["Valor"]],
            textposition="inside",
            textfont=dict(color="#172b43", size=12),
        )
    )
    figura.update_layout(
        title="Custos acumulados por projeto",
        xaxis_title="Custo acumulado",
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)",
        font=dict(color="#f7f9fc"),
        xaxis=dict(gridcolor="rgba(247,249,252,.18)", zerolinecolor="rgba(247,249,252,.18)"),
        margin=dict(l=100, r=20, t=50, b=20),
        height=max(300, 80 * len(por_projeto)),
    )
    st.plotly_chart(figura, width="stretch")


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


@medir_tempo("indicadores_central")
@st.cache_data(ttl=15, show_spinner=False)
def _carregar_indicadores_central():
    """Números da Central por destino (valor principal + alerta). Uma falha
    num módulo deixa só o card dele sem número ("—"), sem derrubar a tela."""
    indicadores = {}

    try:
        from database.cartoes_store import resumir_cartoes

        abertas, vencidas = resumir_cartoes()
        indicadores[PAINEL_CARTOES] = Indicador(
            abertas, "ações abertas", vencidas, "ações vencidas"
        )
    except (KeyError, SQLAlchemyError):
        logger.exception("Falha ao carregar indicadores dos Cartões Q-MAX.")
        indicadores[PAINEL_CARTOES] = Indicador(None, "indicador indisponível")

    try:
        from database.cn_store import resumir_cns

        total_cns, cns_atrasadas = resumir_cns()
        indicadores["grupo_confiabilidade"] = Indicador(
            int(total_cns), "CNs ativas", int(cns_atrasadas), "CNs atrasadas"
        )
    except (ImportError, KeyError, SQLAlchemyError, pd.errors.DatabaseError):
        logger.exception("Falha ao carregar indicadores das CNs.")
        indicadores["grupo_confiabilidade"] = Indicador(None, "indicador indisponível")

    try:
        from database.calibration_store import resumir_equipamentos

        total_equipamentos, vencidos = resumir_equipamentos()
        indicadores["Gestão de Calibração"] = Indicador(
            int(total_equipamentos), "equipamentos", int(vencidos), "calibrações vencidas"
        )
    except (KeyError, SQLAlchemyError, pd.errors.DatabaseError):
        logger.exception("Falha ao carregar indicadores de calibração.")
        indicadores["Gestão de Calibração"] = Indicador(None, "indicador indisponível")

    try:
        from database.ftq_store import resumir_ftq

        defeitos, mes, pendentes = resumir_ftq()
        indicadores[PAINEL_FTQ] = Indicador(
            defeitos, f"defeitos em {mes}" if mes else "defeitos importados",
            pendentes, "pendentes de saneamento",
        )
    except (KeyError, SQLAlchemyError, pd.errors.DatabaseError):
        logger.exception("Falha ao carregar indicadores do FTQ.")
        indicadores[PAINEL_FTQ] = Indicador(None, "indicador indisponível")

    return indicadores


if st.session_state.get("painel_ativo") in REDIRECIONAMENTOS:
    st.session_state.painel_ativo = REDIRECIONAMENTOS[st.session_state.painel_ativo]
elif st.session_state.get("painel_ativo") not in DESTINOS_VALIDOS:
    st.session_state.painel_ativo = "Home"

tipo_painel = st.session_state.painel_ativo
st.markdown(css_entrada_painel(tipo_painel), unsafe_allow_html=True)
if tipo_painel == "Home":
    def _navegar_central(destino):
        st.session_state.painel_ativo = destino
        st.rerun()

    render_central(
        usuario_logado,
        _carregar_indicadores_central(),
        _navegar_central,
        agora=converter_para_horario_local(agora_utc()),
        pode_administrar=tem_permissao(usuario_logado, "usuarios.administrar"),
    )
    st.stop()

if tipo_painel in GRUPOS_FERRAMENTAS:
    grupo = GRUPOS_FERRAMENTAS[tipo_painel]
    if st.button("⬅️ Voltar à Central de Ferramentas", key="voltar_central_grupo"):
        st.session_state.painel_ativo = "Home"
        st.rerun()
    st.markdown(
        f"<div class='header-blue'>{grupo['icone']} {grupo['titulo']}</div>",
        unsafe_allow_html=True,
    )
    st.caption(grupo["descricao"])
    st.subheader("Ferramentas da área")
    paineis_grupo = [
        PAINEIS_POR_NOME[nome]
        for nome in grupo["paineis"]
    ]
    for inicio in range(0, len(paineis_grupo), 2):
        colunas_cards = st.columns(2)
        for coluna, (painel, icone, titulo, descricao) in zip(
            colunas_cards, paineis_grupo[inicio : inicio + 2]
        ):
            with coluna:
                st.markdown(
                    f"""
                    <div class="hub-card">
                        <div class="hub-icon">{icone}</div>
                        <div class="hub-title">{titulo}</div>
                        <div class="hub-copy">{descricao}</div>
                    </div>
                    """,
                    unsafe_allow_html=True,
                )
                if st.button(
                    "Acessar ferramenta →",
                    key=f"acessar_ferramenta_{tipo_painel}_{painel}",
                    use_container_width=True,
                ):
                    st.session_state.painel_ativo = painel
                    st.rerun()
    st.stop()

if st.button("⬅️ Voltar à Central de Cards", key="voltar_central_cards"):
    st.session_state.painel_ativo = "Home"
    st.rerun()
titulo_painel = (
    "✅ Conectados com a qualidade" if tipo_painel == PAINEL_CARTOES else tipo_painel
)
st.markdown(
    f"<div class='header-blue'>{titulo_painel}</div>",
    unsafe_allow_html=True,
)

arquivo_usuario = None
arquivo_target = None
if tipo_painel in PERMISSAO_UPLOAD_PAINEL and not pode_enviar_planilha(tipo_painel):
    st.caption(
        "🔒 Seu perfil permite apenas consulta. O envio de planilhas é "
        "restrito aos perfis ADMIN e QUALIDADE."
    )
elif tipo_painel in {
    "Dashboard Operacional",
    "Custos da não Qualidade",
    "Organograma Semanal",
}:
    configuracao_upload = {
        "Dashboard Operacional": (
            "Carregue a planilha de dados",
            ["csv", "txt", "xlsx", "xlsm"],
            "arquivo_forms",
        ),
        "Custos da não Qualidade": (
            "Carregue a planilha de custos da não qualidade",
            ["xlsx", "xlsm"],
            "arquivo_custos",
        ),
        "Organograma Semanal": (
            "Carregue a planilha do organograma semanal",
            ["xlsx", "xlsm", "xlsb"],
            "arquivo_organograma",
        ),
    }
    rotulo_upload, extensoes_upload, chave_upload = configuracao_upload[tipo_painel]
    arquivo_usuario = st.file_uploader(
        rotulo_upload,
        type=extensoes_upload,
        max_upload_size=MAX_SPREADSHEET_FILE_MB,
        help=(
            f"Limite de {MAX_SPREADSHEET_FILE_MB} MB; planilhas também são "
            "verificadas quanto a tamanho expandido, linhas, colunas e células."
        ),
        key=chave_upload,
    )
elif tipo_painel == "Target Gerência":
    arquivo_target = st.file_uploader(
        "Carregue a planilha com a aba Target Gerência",
        type=["xlsx", "xlsm"],
        max_upload_size=MAX_SPREADSHEET_FILE_MB,
        key="arquivo_target_gerencia",
    )

if tipo_painel == "Gestão de Calibração":
    render_gestao_calibracao(usuario_logado)
elif tipo_painel == "Gestão de CN's":
    try:
        from core.cn_management import render_gestao_cns
    except ModuleNotFoundError as erro:
        if erro.name not in {"core.cn_management", "database.cn_store"}:
            raise
        st.error(
            "O módulo Gestão de CN's não está completo nesta publicação."
        )
        st.info(
            "Publique também os arquivos `core/cn_management.py` e "
            "`database/cn_store.py` junto com `app.py`."
        )
    else:
        render_gestao_cns(usuario_logado)
elif tipo_painel == "⚙ Administração":
    render_administracao_global(usuario_logado)
elif tipo_painel == PAINEL_CADASTROS:
    render_cadastros_mestres(usuario_logado)
elif tipo_painel == PAINEL_CARTOES:
    render_cartoes(usuario_logado)
elif tipo_painel == PAINEL_FTQ:
    render_ftq(usuario_logado)
elif tipo_painel == "Custos da não Qualidade":
    try:
        colunas_adicionais = None
        if arquivo_usuario is not None:
            df_custos_upload, colunas_adicionais = construir_dataframe_custos(
                arquivo_usuario
            )
            if salvar_upload_se_necessario(
                arquivo_usuario,
                "custos_qualidade",
                df_custos_upload,
            ):
                st.success(
                    f"✓ {len(df_custos_upload)} lançamento(s) adicionados ao histórico."
                )
            else:
                    st.info(
                        "Este conteúdo já está no histórico compartilhado; "
                        "nenhuma linha duplicada foi adicionada."
                    )

        df_custos_historico = carregar_dataframe_cacheado("custos_qualidade")
        if df_custos_historico.empty:
            st.info("Ainda não há custos salvos. Carregue uma planilha para iniciar o histórico.")
        else:
            exibir_painel_custos(df_custos_historico, colunas_adicionais)
    except (
        ValueError,
        PermissionError,
        KeyError,
        TypeError,
        OSError,
        ImportError,
        SQLAlchemyError,
        zipfile.BadZipFile,
    ) as erro:
        if isinstance(erro, SQLAlchemyError):
            logger.exception("Falha de banco ao processar a planilha de custos.")
            st.error(
                "Não foi possível acessar o histórico de custos. "
                "Tente novamente ou contate o suporte."
            )
        else:
            st.error(mensagem_erro_operacao("Erro ao processar a planilha de custos", erro))
elif tipo_painel == "Organograma Semanal":
    if arquivo_usuario is not None:
        try:
            exibir_painel_organograma(arquivo_usuario)
        except (ValueError, KeyError, TypeError, OSError, ImportError, zipfile.BadZipFile) as erro:
            st.error(mensagem_erro_operacao("Erro ao processar a planilha do organograma", erro))
    else:
        st.caption("Formatos aceitos: Excel (.xlsx, .xlsm, .xlsb).")
elif tipo_painel == "Target Gerência":
    try:
        if arquivo_target is None:
            st.info(
                "Carregue a planilha de origem para recalcular os targets ponderados, "
                "o realizado e o ritmo semanal."
            )
        else:
            target_gerencia = ler_target_gerencia_excel(arquivo_target)
            exibir_painel_target_gerencia(target_gerencia)
    except (ValueError, KeyError, TypeError, OSError, InvalidFileException, zipfile.BadZipFile) as erro:
        st.error(mensagem_erro_operacao("Erro ao processar a aba Target Gerência", erro))
elif tipo_painel in {
    "Dashboard Operacional",
    "Visão Executiva Q-MAX",
    "Relatórios",
}:
    try:
        mapa_equipe_upload = {}
        if arquivo_usuario is not None and tipo_painel == "Dashboard Operacional":
            try:
                df_bruto, linhas_invalidas = tentar_ler_conteudo_do_arquivo(
                    arquivo_usuario
                )
                problemas_cabecalho = validar_duplicidade_colunas(df_bruto)
                if problemas_cabecalho:
                    st.warning("Cabeçalhos duplicados encontrados: " + ", ".join(
                        problema.coluna for problema in problemas_cabecalho
                    ))
                mapa_equipe_upload = construir_mapa_equipe_excel(arquivo_usuario)
                df_estrutura = diagnosticar_estrutura_forms(df_bruto)
                df_forms_upload, _ = construir_dataframe_forms(
                    df_bruto,
                    mapa_equipe_upload,
                )
                if df_estrutura.empty:
                    df_suspeitas, colunas_sem_validacao = validar_colunas_forms(
                        df_bruto
                    )
                else:
                    df_suspeitas = pd.DataFrame()
                    colunas_sem_validacao = []

                with st.container(border=True):
                    st.subheader("Validação do arquivo de ações")
                    if df_estrutura.empty:
                        st.success("✓ Estrutura de colunas correta")
                    else:
                        st.warning("⚠️ Possível alteração na estrutura das colunas")
                        with st.expander(
                            "Ver colunas deslocadas ou cabeçalhos suspeitos",
                            expanded=True,
                        ):
                            st.dataframe(
                                df_estrutura,
                                hide_index=True,
                                use_container_width=True,
                            )
                    st.success("✓ Colunas obrigatórias do painel encontradas")
                    if not df_estrutura.empty:
                        st.info(
                            "A validação dos tipos foi pausada para evitar alertas "
                            "incorretos enquanto a estrutura das colunas é revisada."
                        )
                    if colunas_sem_validacao:
                        st.warning(
                            "⚠️ Não foi possível validar as colunas "
                            f"{', '.join(colunas_sem_validacao)}: elas não existem "
                            "na planilha."
                        )
                    if df_suspeitas.empty:
                        st.success("✓ Tipos válidos nas colunas verificadas")
                    else:
                        registros_suspeitos = int(df_suspeitas["Linha"].nunique())
                        st.warning(f"⚠️ {registros_suspeitos} registro(s) suspeito(s)")
                        with st.expander("Ver registros para revisar"):
                            st.dataframe(
                                df_suspeitas,
                                hide_index=True,
                                use_container_width=True,
                            )

                if linhas_invalidas > 0:
                    st.warning(
                        f"⚠️ {linhas_invalidas} linha(s) foram ignoradas por "
                        "inconsistência de estrutura para garantir a apuração correta "
                        "dos indicadores."
                    )
                if salvar_upload_se_necessario(
                    arquivo_usuario,
                    "acoes_qualidade",
                    df_forms_upload,
                ):
                    st.success(
                        f"✓ {len(df_forms_upload)} ação(ões) adicionadas ao histórico."
                    )
                else:
                    st.info(
                        "Este conteúdo já está no histórico compartilhado; "
                        "nenhuma ação duplicada foi adicionada."
                    )
            except (
                ValueError,
                PermissionError,
                KeyError,
                TypeError,
                OSError,
                ImportError,
                InvalidFileException,
                zipfile.BadZipFile,
            ) as erro:
                st.error(mensagem_erro_operacao("Erro ao processar o arquivo de ações", erro))

        df_forms_historico = carregar_dataframe_cacheado("acoes_qualidade")
        if df_forms_historico.empty:
            st.info(
                "Ainda não há ações salvas. Carregue uma planilha para iniciar o histórico."
            )
            st.stop()
        df_forms, colunas = construir_dataframe_forms(
            df_forms_historico,
            mapa_equipe_upload,
        )
        st.caption(
            f"Histórico consolidado: {len(df_forms)} ação(ões) carregadas do banco."
        )

        meses_disponiveis = sorted(
            [mes for mes in df_forms[colunas["mes"]].dropna().unique() if str(mes).strip()],
            key=lambda mes: MONTH_ORDER.get(normalizar_mes(mes), 999),
        )
        if not meses_disponiveis:
            raise ValueError("Não foi possível identificar o mês da ação no campo MÊS da planilha FORMS.")

        if tipo_painel == "Dashboard Operacional":
            exibir_dashboard_operacional(
                df_forms,
                colunas,
                meses_disponiveis,
            )
        elif tipo_painel == "Visão Executiva Q-MAX":
            exibir_visao_executiva_acoes(
                df_forms,
                colunas,
                meses_disponiveis,
            )
        else:
            exibir_relatorios_acoes(
                df_forms,
                colunas,
                meses_disponiveis,
            )

    except Exception:
        logger.exception(
            "Falha inesperada ao carregar ou processar o painel %s.",
            tipo_painel,
        )
        st.error(
            "Ocorreu um erro inesperado ao processar este painel. "
            "Tente novamente; se persistir, contate o suporte com o horário "
            "da ocorrência."
        )
