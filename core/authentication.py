"""Interface de autenticação do SGQ: portão único de login e sessão.

Uso no app (antes de qualquer tela ou leitura de dados)::

    usuario = exigir_login()
    render_barra_lateral_usuario(usuario)

Há uma única chave de sessão (``CHAVE_SESSAO``). O usuário é revalidado no
banco a cada execução da página, então desativação ou troca de perfil têm
efeito imediato. Não há expiração por inatividade (decisão do projeto).
"""

from __future__ import annotations

import logging
from typing import Any

import streamlit as st
from sqlalchemy.exc import SQLAlchemyError

from core.auth import (
    administrador_configurado,
    autenticar_usuario,
    criar_usuario,
    usuario_ativo,
)
from core.ui_feedback import mensagem_erro_operacao


logger = logging.getLogger(__name__)

CHAVE_SESSAO = "_qmax_usuario"
# Chaves de sessão usadas antes da unificação; descartadas ao entrar/sair.
_CHAVES_SESSAO_LEGADAS = ("_usuario_gestao_calibracao", "_usuario_gestao_cns")
_MENSAGEM_FALHA_BANCO = (
    "Não foi possível acessar o banco de dados agora. "
    "Tente novamente em instantes ou contate o suporte."
)


def usuario_sessao() -> dict[str, Any] | None:
    """Usuário da sessão revalidado no banco, ou ``None``."""
    sessao = st.session_state.get(CHAVE_SESSAO)
    if not isinstance(sessao, dict) or not sessao.get("email"):
        return None
    usuario = usuario_ativo(sessao["email"])
    if usuario is None:
        st.session_state.pop(CHAVE_SESSAO, None)
        return None
    st.session_state[CHAVE_SESSAO] = usuario
    return usuario


def encerrar_sessao() -> None:
    """Sai do sistema descartando todo o estado da sessão (inclui caches de
    análises e seleções de tela, que não devem passar para outro usuário)."""
    st.session_state.clear()


def _iniciar_sessao(usuario: dict[str, Any]) -> None:
    for chave in _CHAVES_SESSAO_LEGADAS:
        st.session_state.pop(chave, None)
    st.session_state[CHAVE_SESSAO] = usuario


def _render_formulario_login() -> None:
    with st.form("login_sgq"):
        email = st.text_input("E-mail", key="login_sgq_email")
        senha = st.text_input("Senha", type="password", key="login_sgq_senha")
        enviado = st.form_submit_button("Entrar", type="primary")
    if not enviado:
        return
    try:
        usuario = autenticar_usuario(email, senha)
    except ValueError as erro:
        # Validação de e-mail ou bloqueio por tentativas: mensagem própria.
        st.error(str(erro))
        return
    except SQLAlchemyError:
        logger.exception("Falha de banco na autenticação.")
        st.error(_MENSAGEM_FALHA_BANCO)
        return
    if usuario is None:
        st.error("Credenciais inválidas ou solicitação ainda não aprovada.")
        return
    _iniciar_sessao(usuario)
    st.rerun()


def _render_formulario_solicitacao() -> None:
    with st.form("solicitar_acesso_sgq"):
        nome = st.text_input("Nome completo", key="solicitar_sgq_nome")
        email = st.text_input("E-mail corporativo", key="solicitar_sgq_email")
        senha = st.text_input(
            "Senha (mínimo 12 caracteres)",
            type="password",
            key="solicitar_sgq_senha",
        )
        confirmacao = st.text_input(
            "Confirme a senha",
            type="password",
            key="solicitar_sgq_confirmar_senha",
        )
        enviado = st.form_submit_button("Enviar solicitação")
    if not enviado:
        return
    if senha != confirmacao:
        st.error("As senhas não coincidem.")
        return
    try:
        criar_usuario(nome, email, senha)
    except ValueError as erro:
        st.error(mensagem_erro_operacao("Não foi possível solicitar acesso", erro))
    except SQLAlchemyError:
        logger.exception("Falha de banco ao criar solicitação de acesso.")
        st.error(_MENSAGEM_FALHA_BANCO)
    else:
        st.success(
            "Solicitação registrada. O acesso ficará disponível após aprovação "
            "de um administrador."
        )


def _render_tela_login() -> None:
    from core.login_visual import CSS_LOGIN, marca_login, vitrine_html

    st.markdown(CSS_LOGIN, unsafe_allow_html=True)
    vitrine, formulario = st.columns([1.35, 1], gap="large", vertical_alignment="center")
    vitrine.markdown(vitrine_html(), unsafe_allow_html=True)
    with formulario, st.container(key="qmax_login_painel"):
        st.markdown(marca_login(), unsafe_allow_html=True)
        entrar, solicitar = st.tabs(["Entrar", "Solicitar acesso"])
        with entrar:
            _render_formulario_login()
        with solicitar:
            _render_formulario_solicitacao()
    try:
        if not administrador_configurado():
            st.info(
                "Ainda não existe administrador. No ambiente local, crie o primeiro "
                "administrador com `python -m database.provision_calibration_admin`."
            )
    except SQLAlchemyError:
        logger.exception("Falha ao consultar a configuração de administrador.")


def exigir_login() -> dict[str, Any]:
    """Retorna o usuário autenticado; sem sessão válida, mostra o login e
    interrompe a execução da página (nenhuma tela abaixo é renderizada)."""
    try:
        usuario = usuario_sessao()
    except SQLAlchemyError:
        logger.exception("Falha ao validar a sessão do usuário.")
        st.error(_MENSAGEM_FALHA_BANCO)
        st.stop()
    if usuario is not None:
        return usuario
    _render_tela_login()
    st.stop()


def render_barra_lateral_usuario(usuario: dict[str, Any]) -> None:
    with st.sidebar:
        st.markdown(f"**{usuario['nome']}**")
        st.caption(f"{usuario['email']} · Perfil {usuario['perfil']}")
        if st.button("Sair", key="sair_sgq", use_container_width=True):
            encerrar_sessao()
            st.rerun()


__all__ = [
    "CHAVE_SESSAO",
    "encerrar_sessao",
    "exigir_login",
    "render_barra_lateral_usuario",
    "usuario_sessao",
]
