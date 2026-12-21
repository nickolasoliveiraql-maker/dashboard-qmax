import logging
from datetime import date
from typing import Any

import streamlit as st
from sqlalchemy.exc import SQLAlchemyError

from core.auth import (
    PERFIS_USUARIO,
    TAMANHO_MINIMO_MOTIVO,
    alterar_perfil_usuario,
    aprovar_solicitacao,
    desativar_usuario,
    listar_usuarios,
    reativar_usuario,
    rejeitar_solicitacao,
    tem_permissao,
)
from core.pagination import (
    exibir_controles_paginacao,
    parametros_paginacao,
    separar_pagina,
)
from core.ui_feedback import confirmar_acao_sensivel, exibir_erro_operacao
from core.ui_kit import area_secao, barra_abas, recarregar
from database.audit_queries import carregar_auditoria_geral
from database.audit_store import MODULOS_AUDITORIA


logger = logging.getLogger(__name__)

SECAO_USUARIOS = "👥 Usuários"
SECAO_SOLICITACOES = "📨 Solicitações de acesso"
SECAO_PERFIS = "🔑 Perfis e permissões"
SECAO_AUDITORIA = "🧾 Auditoria geral"
SECAO_NOTIFICACOES = "🔔 Notificações"
SECAO_CADASTROS_CN = "🗂️ Cadastros CN"
SECAO_LOGS = "Logs"
SECAO_CONFIGURACOES = "Configurações"
SECOES = [
    SECAO_USUARIOS, SECAO_SOLICITACOES, SECAO_PERFIS, SECAO_AUDITORIA,
    SECAO_NOTIFICACOES, SECAO_CADASTROS_CN, SECAO_LOGS, SECAO_CONFIGURACOES,
]
_MENSAGEM = "adm_mensagem"


def _concluir(mensagem: str) -> None:
    """Guarda a confirmação para depois da recarga (senão ela some na hora)."""
    st.session_state[_MENSAGEM] = mensagem
    recarregar()


def _gerar_tela_solicitacoes_acesso(usuario: dict[str, Any]) -> None:
    if usuario["perfil"] != "ADMIN":
        st.error("Somente o perfil ADMIN pode administrar acessos.")
        return
    st.subheader("Solicitações de acesso")
    try:
        pendentes = listar_usuarios(usuario["email"], "PENDENTE")
        if pendentes.empty:
            st.info("Não há solicitações pendentes.")
        else:
            st.dataframe(
                pendentes[["nome", "email", "criado_em"]],
                hide_index=True,
                width="stretch",
            )
            rotulos = {
                f"{linha.id} — {linha.nome} ({linha.email})": int(linha.id)
                for linha in pendentes.itertuples(index=False)
            }
            escolha = st.selectbox(
                "Solicitação",
                list(rotulos),
                key="solicitacao_cal_pendente",
            )
            perfil = st.selectbox(
                "Perfil a conceder",
                ["QUALIDADE", "LEITOR", "ADMIN"],
                key="perfil_solicitacao_cal",
            )
            confirmar_decisao = confirmar_acao_sensivel(
                f"confirmar_decisao_acesso_cal_{rotulos[escolha]}",
                f"a decisão de acesso para {escolha}",
            )
            aprovar, rejeitar = st.columns(2)
            if aprovar.button(
                "Aprovar solicitação",
                type="primary",
                key="aprovar_usuario_cal",
                width="stretch",
                disabled=not confirmar_decisao,
            ):
                aprovar_solicitacao(
                    rotulos[escolha],
                    usuario["email"],
                    perfil,
                )
                _concluir("Usuário aprovado.")
            if rejeitar.button(
                "Rejeitar solicitação",
                key="rejeitar_usuario_cal",
                width="stretch",
                disabled=not confirmar_decisao,
            ):
                rejeitar_solicitacao(rotulos[escolha], usuario["email"])
                _concluir("Solicitação rejeitada.")
    except (SQLAlchemyError, ValueError, PermissionError) as erro:
        exibir_erro_operacao(
            logger,
            "Falha ao administrar solicitações de acesso.",
            "Não foi possível concluir a operação de solicitações",
            erro,
        )


def _motivo_valido(motivo: str) -> bool:
    return len(motivo.strip()) >= TAMANHO_MINIMO_MOTIVO


def _campo_motivo(chave: str, rotulo: str = "Motivo da alteração") -> str:
    return st.text_input(
        f"{rotulo} (obrigatório)",
        key=chave,
        max_chars=500,
        help=(
            "Registrado na trilha de auditoria. "
            f"Mínimo de {TAMANHO_MINIMO_MOTIVO} caracteres."
        ),
    )


def _gerar_tela_usuarios(usuario: dict[str, Any]) -> None:
    if usuario["perfil"] != "ADMIN":
        st.error("Somente o perfil ADMIN pode administrar acessos.")
        return
    st.subheader("Usuários")
    try:
        ativos = listar_usuarios(usuario["email"], "ATIVO")
        inativos = listar_usuarios(usuario["email"], "INATIVO")
    except (SQLAlchemyError, ValueError, PermissionError) as erro:
        exibir_erro_operacao(
            logger,
            "Falha ao consultar usuários.",
            "Não foi possível carregar os usuários",
            erro,
        )
        return

    if ativos.empty:
        st.info("Não há usuários ativos.")
    else:
        st.dataframe(
            ativos[["nome", "email", "perfil", "aprovado_em"]],
            hide_index=True,
            width="stretch",
        )
        desativaveis = ativos[ativos["email"] != usuario["email"]]
        if not desativaveis.empty:
            with st.expander("Desativar acesso de um usuário"):
                st.caption(
                    "Use para desligamentos ou mudanças de função. O cadastro e o "
                    "histórico são preservados; o acesso pode ser reativado depois."
                )
                opcoes = {
                    f"{linha.id} — {linha.nome} ({linha.email}) · {linha.perfil}": int(linha.id)
                    for linha in desativaveis.itertuples(index=False)
                }
                escolha = st.selectbox(
                    "Usuário a desativar",
                    list(opcoes),
                    key="usuario_desativar_admin",
                )
                motivo = _campo_motivo("motivo_desativar_admin", "Motivo da desativação")
                confirmar = confirmar_acao_sensivel(
                    f"confirmar_desativar_{opcoes[escolha]}",
                    f"a desativação do acesso de {escolha}",
                )
                if st.button(
                    "Desativar acesso",
                    key="botao_desativar_admin",
                    disabled=not (confirmar and _motivo_valido(motivo)),
                ):
                    try:
                        desativar_usuario(opcoes[escolha], usuario["email"], motivo)
                    except (SQLAlchemyError, ValueError, PermissionError) as erro:
                        exibir_erro_operacao(
                            logger,
                            "Falha ao desativar usuário.",
                            "Não foi possível desativar o usuário",
                            erro,
                        )
                    else:
                        _concluir("Acesso desativado.")

    if not inativos.empty:
        st.markdown("#### Usuários inativos")
        st.dataframe(
            inativos[["nome", "email", "perfil"]],
            hide_index=True,
            width="stretch",
        )
        with st.expander("Reativar acesso de um usuário"):
            opcoes_inativos = {
                f"{linha.id} — {linha.nome} ({linha.email}) · {linha.perfil}": int(linha.id)
                for linha in inativos.itertuples(index=False)
            }
            escolha_inativo = st.selectbox(
                "Usuário a reativar",
                list(opcoes_inativos),
                key="usuario_reativar_admin",
            )
            motivo_reativar = _campo_motivo(
                "motivo_reativar_admin", "Motivo da reativação"
            )
            if st.button(
                "Reativar acesso",
                key="botao_reativar_admin",
                disabled=not _motivo_valido(motivo_reativar),
            ):
                try:
                    reativar_usuario(
                        opcoes_inativos[escolha_inativo],
                        usuario["email"],
                        motivo_reativar,
                    )
                except (SQLAlchemyError, ValueError, PermissionError) as erro:
                    exibir_erro_operacao(
                        logger,
                        "Falha ao reativar usuário.",
                        "Não foi possível reativar o usuário",
                        erro,
                    )
                else:
                    _concluir("Acesso reativado.")


def _gerar_tela_perfis_permissoes(usuario: dict[str, Any]) -> None:
    if usuario["perfil"] != "ADMIN":
        st.error("Somente o perfil ADMIN pode administrar permissões.")
        return
    st.subheader("Perfis e permissões")
    try:
        ativos = listar_usuarios(usuario["email"], "ATIVO")
        if ativos.empty:
            st.info("Não há usuários ativos.")
            return
        alteraveis = ativos[ativos["email"] != usuario["email"]]
        if alteraveis.empty:
            st.caption("Não há outros usuários ativos para alterar.")
            return
        opcoes = {
            f"{linha.id} — {linha.nome} ({linha.email})": linha
            for linha in alteraveis.itertuples(index=False)
        }
        selecionado = st.selectbox(
            "Usuário",
            list(opcoes),
            key="usuario_cal_alterar_perfil",
        )
        novo_perfil = st.selectbox(
            "Perfil",
            list(PERFIS_USUARIO),
            index=list(PERFIS_USUARIO).index(opcoes[selecionado].perfil),
            key="novo_perfil_cal",
        )
        motivo_perfil = _campo_motivo("motivo_alterar_perfil_admin")
        confirmar_perfil = confirmar_acao_sensivel(
            f"confirmar_perfil_cal_{opcoes[selecionado].id}_{novo_perfil}",
            f"a alteração do perfil de {selecionado} para {novo_perfil}",
        )
        if st.button(
            "Salvar perfil",
            key="salvar_perfil_cal",
            disabled=not (confirmar_perfil and _motivo_valido(motivo_perfil)),
        ):
            alterar_perfil_usuario(
                int(opcoes[selecionado].id),
                usuario["email"],
                novo_perfil,
                motivo_perfil,
            )
            _concluir("Perfil atualizado.")
    except (SQLAlchemyError, ValueError, PermissionError) as erro:
        exibir_erro_operacao(
            logger,
            "Falha ao alterar perfil de usuário.",
            "Não foi possível atualizar o perfil",
            erro,
        )


def _gerar_tela_auditoria_geral(usuario: dict[str, Any]) -> None:
    st.subheader("Auditoria Geral")
    st.caption(
        "Trilha única de todos os módulos. Os registros são somente inserção: "
        "o banco recusa qualquer alteração ou exclusão."
    )
    chave_paginacao = "pagina_admin_auditoria_geral"
    linha1 = st.columns(3)
    modulo = linha1[0].selectbox(
        "Módulo",
        ["Todos", *MODULOS_AUDITORIA],
        key=f"{chave_paginacao}_modulo",
    )
    busca_entidade = linha1[1].text_input(
        "Registro",
        placeholder="Equipamento, CN ou e-mail",
        key=f"{chave_paginacao}_entidade",
    ).strip()
    busca_usuario = linha1[2].text_input(
        "Usuário",
        placeholder="Quem fez a ação",
        key=f"{chave_paginacao}_usuario",
    ).strip()
    linha2 = st.columns(3)
    busca_campo = linha2[0].text_input(
        "Campo / Evento",
        key=f"{chave_paginacao}_campo",
    ).strip()
    busca_tipo = linha2[1].text_input(
        "Tipo",
        placeholder="Ex.: EDIÇÃO, EVENTO",
        key=f"{chave_paginacao}_tipo",
    ).strip()
    periodo = linha2[2].date_input(
        "Período",
        value=(date.today().replace(day=1), date.today()),
        key=f"{chave_paginacao}_periodo",
    )
    data_inicio = data_fim = None
    if isinstance(periodo, (tuple, list)) and len(periodo) == 2:
        data_inicio, data_fim = periodo
    estado_filtros = (
        modulo,
        busca_entidade,
        busca_usuario,
        busca_campo,
        busca_tipo,
        data_inicio,
        data_fim,
    )
    chave_filtros = f"{chave_paginacao}_filtros_aplicados"
    if st.session_state.get(chave_filtros) != estado_filtros:
        st.session_state[chave_paginacao] = 1
        st.session_state[chave_filtros] = estado_filtros
    limite, deslocamento = parametros_paginacao(chave_paginacao)
    try:
        auditoria_geral = carregar_auditoria_geral(
            usuario["email"],
            limite,
            deslocamento,
            modulo="" if modulo == "Todos" else modulo,
            busca_entidade=busca_entidade,
            busca_usuario=busca_usuario,
            busca_campo=busca_campo,
            busca_tipo=busca_tipo,
            data_inicio=data_inicio,
            data_fim=data_fim,
        )
    except (SQLAlchemyError, PermissionError, ValueError) as erro:
        exibir_erro_operacao(
            logger,
            "Falha ao carregar auditoria geral.",
            "Não foi possível carregar a auditoria geral",
            erro,
        )
        return
    auditoria_geral, tem_proxima = separar_pagina(auditoria_geral)
    if auditoria_geral.empty:
        st.info("Não há registros com os filtros selecionados.")
    else:
        st.dataframe(
            auditoria_geral,
            hide_index=True,
            width="stretch",
        )
    exibir_controles_paginacao(chave_paginacao, tem_proxima)


@st.fragment
def render_administracao_global(usuario: dict[str, Any]) -> None:
    if not tem_permissao(usuario, "usuarios.administrar"):
        st.error("Somente o perfil ADMIN pode acessar a Administração.")
        return

    secao = barra_abas(SECOES, "administracao", gestao=[SECAO_LOGS, SECAO_CONFIGURACOES])
    mensagem = st.session_state.pop(_MENSAGEM, None)
    if mensagem:
        st.success(mensagem)
    with area_secao("administracao", secao):
        _render_secao(secao, usuario)


def _render_secao(secao: str, usuario: dict[str, Any]) -> None:
    if secao == SECAO_USUARIOS:
        _gerar_tela_usuarios(usuario)
    elif secao == SECAO_SOLICITACOES:
        _gerar_tela_solicitacoes_acesso(usuario)
    elif secao == SECAO_PERFIS:
        _gerar_tela_perfis_permissoes(usuario)
    elif secao == SECAO_AUDITORIA:
        _gerar_tela_auditoria_geral(usuario)
    elif secao == SECAO_NOTIFICACOES:
        st.subheader("Notificações")
        try:
            from database.cn_store import carregar_todas_notificacoes_administracao

            chave_paginacao = "pagina_notificacoes_admin_global"
            limite, deslocamento = parametros_paginacao(chave_paginacao)
            notificacoes_cns = carregar_todas_notificacoes_administracao(
                usuario["email"],
                limite=limite,
                deslocamento=deslocamento,
            )
        except (SQLAlchemyError, PermissionError) as erro:
            exibir_erro_operacao(
                logger,
                "Falha ao carregar notificações globais.",
                "Não foi possível carregar as notificações",
                erro,
            )
        else:
            notificacoes_cns, tem_proxima = separar_pagina(notificacoes_cns)
            if notificacoes_cns.empty:
                st.info("Não há notificações administrativas registradas.")
            else:
                st.dataframe(
                    notificacoes_cns,
                    hide_index=True,
                    width="stretch",
                )
            exibir_controles_paginacao(chave_paginacao, tem_proxima)
    elif secao == SECAO_LOGS:
        st.subheader("Logs")
        st.info("Não há um repositório de logs de aplicação configurado.")
    elif secao == SECAO_CONFIGURACOES:
        st.subheader("Configurações")
        st.info("Não há configurações globais persistidas para administrar.")
    else:
        from core.cn_management import render_administracao_cadastros_mestres

        render_administracao_cadastros_mestres(usuario)
