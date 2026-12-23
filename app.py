import logging

import pandas as pd
import streamlit as st
from sqlalchemy.exc import SQLAlchemyError

from core.auth import tem_permissao
from core.authentication import exigir_login, render_barra_lateral_usuario
from core.calibration_management import (
    render_gestao_calibracao,
)
from core.administration import render_administracao_global
from core.master_data_management import PAINEL_CADASTROS, render_cadastros_mestres
from core.qualidade_cartoes import PAINEL_CARTOES, render_cartoes
from core.ftq import PAINEL_FTQ, render_ftq
from core.custos import PAINEL_CUSTOS, render_custos
from core.ui_kit import CSS_GLOBAL, css_entrada_painel, sem_emoji
from core.central_visual import Indicador, render_central
from core.marca import css_logo_cabecalho
from core.time_utils import agora_utc, converter_para_horario_local
from core.home_navigation import (
    DESTINOS_VALIDOS,
    REDIRECIONAMENTOS,
)
from core.observability import medir_tempo

st.set_page_config(page_title="Gestão avançada de indicadores da qualidade", layout="wide", page_icon=":material/insights:")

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
    </style>
    """,
    unsafe_allow_html=True,
)
st.markdown(CSS_GLOBAL + css_logo_cabecalho(), unsafe_allow_html=True)

# Portão único de login: sem sessão válida, a tela de login é exibida e a
# execução para aqui — nenhuma tela, indicador ou upload abaixo é alcançado.
usuario_logado = exigir_login()
render_barra_lateral_usuario(usuario_logado)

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
        indicadores["Gestão de CN's"] = Indicador(
            int(total_cns), "CNs ativas", int(cns_atrasadas), "CNs atrasadas"
        )
    except (ImportError, KeyError, SQLAlchemyError, pd.errors.DatabaseError):
        logger.exception("Falha ao carregar indicadores das CNs.")
        indicadores["Gestão de CN's"] = Indicador(None, "indicador indisponível")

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

    try:
        from database.cnq_store import resumir_custos

        ano, total, revisar = resumir_custos()
        if ano is not None:
            indicadores[PAINEL_CUSTOS] = Indicador(
                round(total / 1000), f"mil reais em {ano}", revisar, "custos a revisar"
            )
    except (KeyError, SQLAlchemyError):
        logger.exception("Falha ao carregar indicadores de custos.")
        indicadores[PAINEL_CUSTOS] = Indicador(None, "indicador indisponível")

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

if st.button("Voltar à Central de Cards", key="voltar_central_cards",
             icon=":material/arrow_back:"):
    st.session_state.painel_ativo = "Home"
    st.rerun()
titulo_painel = (
    "Conectados com a qualidade" if tipo_painel == PAINEL_CARTOES else sem_emoji(tipo_painel)
)
st.markdown(
    f"<div class='header-blue'>{titulo_painel}</div>",
    unsafe_allow_html=True,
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
elif tipo_painel == PAINEL_CUSTOS:
    render_custos(usuario_logado)
