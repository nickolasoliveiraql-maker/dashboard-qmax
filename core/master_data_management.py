"""Tela genérica dos cadastros mestres (``md_*``).

Uma única tela atende todos os cadastros declarados em
``database.master_data.CADASTROS``: lista com busca e filtro de inativos,
inclusão, edição com motivo e desativação/reativação com motivo. As regras
de negócio e as permissões são verificadas no servidor; aqui a interface só
esconde o que o perfil não pode fazer.
"""

from __future__ import annotations

from datetime import date, datetime, time
from decimal import Decimal
import logging
from typing import Any, Iterable, Mapping

import pandas as pd
import streamlit as st
from sqlalchemy.exc import SQLAlchemyError

from core.auth import TAMANHO_MINIMO_MOTIVO, tem_permissao
from core.time_utils import converter_para_horario_local
from core.ui_feedback import confirmar_acao_sensivel, exibir_erro_operacao
from core.ui_kit import area_secao, barra_abas, recarregar
from database.master_data import (
    CADASTROS,
    PERMISSAO_EDITAR,
    Cadastro,
    Campo,
    atualizar_registro,
    contar_em_cadastros,
    criar_registro,
    desativar_registro,
    listar_registros,
    opcoes_referencia,
    reativar_registro,
)
from database.colaboradores_sync import (
    PERMISSAO_SINCRONIZAR,
    executar_sincronizacao,
    planejar_sincronizacao,
)
from database.master_data_import import (
    ABA_PNS,
    ABA_PPAP,
    AJUSTE,
    AVISO,
    ERRO,
    PERMISSAO_IMPORTAR,
    executar_carga,
    planejar_carga,
)


logger = logging.getLogger(__name__)

PAINEL_CADASTROS = "Cadastros Mestres"
_ERROS_TRATADOS = (SQLAlchemyError, ValueError, PermissionError)


# ---------------------------------------------------------------------------
# Formatação (funções puras, testáveis sem Streamlit)
# ---------------------------------------------------------------------------


def formatar_valor(campo: Campo | None, valor: Any, rotulos: Mapping[int, str]) -> str:
    if valor is None:
        return ""
    if campo is not None and campo.tipo == "referencia":
        return rotulos.get(valor, f"#{valor}")
    if isinstance(valor, bool):
        return "Sim" if valor else "Não"
    if isinstance(valor, Decimal):
        texto = format(valor.normalize(), "f")
        return texto.replace(".", ",")
    if isinstance(valor, datetime):
        return converter_para_horario_local(valor).strftime("%d/%m/%Y %H:%M")
    if isinstance(valor, date):
        return valor.strftime("%d/%m/%Y")
    if isinstance(valor, time):
        return valor.strftime("%H:%M")
    return str(valor)


def tabela_exibicao(
    cadastro: Cadastro,
    registros: Iterable[Mapping[str, Any]],
    rotulos_referencia: Mapping[str, Mapping[int, str]],
    *,
    incluir_inativos: bool = False,
) -> pd.DataFrame:
    """Converte os registros em tabela legível (referências pelo código)."""
    linhas = []
    for registro in registros:
        linha = {
            cadastro.rotulo_codigo: registro["codigo"],
            cadastro.rotulo_descricao: registro["descricao"],
        }
        for campo in cadastro.campos:
            if campo.nome not in registro:
                continue  # campo oculto para o perfil (ex.: custo padrão)
            linha[campo.rotulo] = formatar_valor(
                campo,
                registro[campo.nome],
                rotulos_referencia.get(campo.referencia or "", {}),
            )
        if incluir_inativos:
            linha["Situação"] = "Ativo" if registro["ativo"] else "Inativo"
            linha["Motivo da desativação"] = registro.get("motivo_desativacao") or ""
        linha["Atualizado por"] = registro["atualizado_por"]
        linha["Atualizado em"] = formatar_valor(None, registro["atualizado_em"], {})
        linhas.append(linha)
    return pd.DataFrame(linhas)


def _rotulo_registro(registro: Mapping[str, Any]) -> str:
    return f"{registro['codigo']} — {registro['descricao']}"


# ---------------------------------------------------------------------------
# Componentes
# ---------------------------------------------------------------------------


def _motivo_valido(motivo: str) -> bool:
    return len((motivo or "").strip()) >= TAMANHO_MINIMO_MOTIVO


def _campo_motivo(chave: str, rotulo: str) -> str:
    return st.text_input(
        f"{rotulo} (obrigatório)",
        key=chave,
        max_chars=500,
        help=(
            "Registrado na trilha de auditoria. "
            f"Mínimo de {TAMANHO_MINIMO_MOTIVO} caracteres."
        ),
    )


def _widget_campo(
    campo: Campo,
    chave: str,
    valor_atual: Any,
    opcoes_ref: Mapping[int, str],
) -> Any:
    rotulo = f"{campo.rotulo}{' *' if campo.obrigatorio else ''}"
    if campo.tipo == "texto":
        return st.text_input(
            rotulo, value=valor_atual or "", key=chave, max_chars=campo.tamanho_maximo
        )
    if campo.tipo == "opcao":
        opcoes = list(campo.opcoes) if campo.obrigatorio else ["", *campo.opcoes]
        indice = opcoes.index(valor_atual) if valor_atual in opcoes else 0
        return st.selectbox(rotulo, opcoes, index=indice, key=chave)
    if campo.tipo == "decimal":
        texto = "" if valor_atual is None else formatar_valor(campo, valor_atual, {})
        return st.text_input(
            rotulo, value=texto, key=chave, placeholder="ex.: 98,5"
        )
    if campo.tipo == "data":
        return st.date_input(rotulo, value=valor_atual, key=chave, format="DD/MM/YYYY")
    if campo.tipo == "hora":
        return st.time_input(rotulo, value=valor_atual, key=chave, step=60)
    if campo.tipo == "booleano":
        return st.checkbox(rotulo, value=bool(valor_atual), key=chave)
    if campo.tipo == "referencia":
        opcoes: dict[Any, str] = dict(opcoes_ref)
        if valor_atual is not None and valor_atual not in opcoes:
            # Referência atual ficou inativa: pode ser mantida, não escolhida.
            opcoes = {valor_atual: f"#{valor_atual} (inativo)", **opcoes}
        if not campo.obrigatorio or not opcoes:
            opcoes = {None: "— não informado —", **opcoes}
        chaves = list(opcoes)
        indice = chaves.index(valor_atual) if valor_atual in chaves else 0
        return st.selectbox(
            rotulo, chaves, index=indice, key=chave, format_func=opcoes.__getitem__
        )
    raise ValueError(f"Tipo de campo não suportado: {campo.tipo!r}.")


def _carregar_rotulos(
    cadastro: Cadastro, email: str, *, incluir_inativos: bool
) -> dict[str, dict[int, str]]:
    return {
        campo.referencia: opcoes_referencia(
            campo.referencia, email, incluir_inativos=incluir_inativos
        )
        for campo in cadastro.campos
        if campo.tipo == "referencia"
    }


def _campos_visiveis(cadastro: Cadastro, usuario: Mapping[str, Any]) -> list[Campo]:
    return [
        campo
        for campo in cadastro.campos
        if campo.permissao is None or tem_permissao(usuario, campo.permissao)
    ]


def _formulario_novo(cadastro: Cadastro, usuario: Mapping[str, Any]) -> None:
    try:
        ativos = _carregar_rotulos(cadastro, usuario["email"], incluir_inativos=False)
    except _ERROS_TRATADOS as erro:
        exibir_erro_operacao(
            logger, "Falha ao carregar opções do cadastro.",
            "Não foi possível carregar as opções", erro,
        )
        return
    faltando = [
        CADASTROS[campo.referencia].rotulo
        for campo in cadastro.campos
        if campo.tipo == "referencia" and campo.obrigatorio and not ativos[campo.referencia]
    ]
    if faltando:
        st.info(
            "Antes de cadastrar aqui, inclua pelo menos um registro ativo em: "
            + ", ".join(faltando) + "."
        )
        return
    prefixo = f"md_novo_{cadastro.chave}"
    with st.form(prefixo, clear_on_submit=True):
        dados: dict[str, Any] = {
            "codigo": st.text_input(
                f"{cadastro.rotulo_codigo} *", key=f"{prefixo}_codigo", max_chars=60,
                help="Não pode ser alterado depois. Letras, números e . _ / -",
            ),
            "descricao": st.text_input(
                f"{cadastro.rotulo_descricao} *", key=f"{prefixo}_descricao",
                max_chars=300,
            ),
        }
        for campo in _campos_visiveis(cadastro, usuario):
            dados[campo.nome] = _widget_campo(
                campo, f"{prefixo}_{campo.nome}", None,
                ativos.get(campo.referencia or "", {}),
            )
        enviado = st.form_submit_button("Cadastrar")
    if enviado:
        try:
            criar_registro(cadastro.chave, dados, usuario["email"])
        except _ERROS_TRATADOS as erro:
            exibir_erro_operacao(
                logger, "Falha ao criar registro de cadastro mestre.",
                "Não foi possível cadastrar", erro,
            )
        else:
            st.session_state["md_mensagem"] = (
                f"{cadastro.rotulo}: {str(dados['codigo']).strip().upper()} cadastrado."
            )
            recarregar()


def _formulario_editar(
    cadastro: Cadastro, usuario: Mapping[str, Any], ativos: list[dict[str, Any]]
) -> None:
    if not ativos:
        st.info("Não há registros ativos para editar.")
        return
    por_id = {registro["id"]: registro for registro in ativos}
    registro_id = st.selectbox(
        "Registro", list(por_id), key=f"md_editar_sel_{cadastro.chave}",
        format_func=lambda chave: _rotulo_registro(por_id[chave]),
    )
    registro = por_id[registro_id]
    try:
        rotulos = _carregar_rotulos(cadastro, usuario["email"], incluir_inativos=False)
    except _ERROS_TRATADOS as erro:
        exibir_erro_operacao(
            logger, "Falha ao carregar opções do cadastro.",
            "Não foi possível carregar as opções", erro,
        )
        return
    # A chave inclui o id: ao trocar de registro, o formulário é recarregado.
    prefixo = f"md_editar_{cadastro.chave}_{registro_id}"
    with st.form(prefixo):
        st.text_input(
            cadastro.rotulo_codigo, value=registro["codigo"], disabled=True,
            key=f"{prefixo}_codigo",
        )
        alteracoes: dict[str, Any] = {
            "descricao": st.text_input(
                f"{cadastro.rotulo_descricao} *", value=registro["descricao"],
                key=f"{prefixo}_descricao", max_chars=300,
            )
        }
        for campo in _campos_visiveis(cadastro, usuario):
            alteracoes[campo.nome] = _widget_campo(
                campo, f"{prefixo}_{campo.nome}", registro.get(campo.nome),
                rotulos.get(campo.referencia or "", {}),
            )
        motivo = _campo_motivo(f"{prefixo}_motivo", "Motivo da alteração")
        enviado = st.form_submit_button("Salvar alterações")
    if enviado:
        try:
            alterados = atualizar_registro(
                cadastro.chave, registro_id, alteracoes, usuario["email"], motivo=motivo
            )
        except _ERROS_TRATADOS as erro:
            exibir_erro_operacao(
                logger, "Falha ao atualizar registro de cadastro mestre.",
                "Não foi possível salvar", erro,
            )
        else:
            if not alterados:
                st.info("Nenhuma alteração para salvar.")
            else:
                st.session_state["md_mensagem"] = (
                    f"{registro['codigo']}: {alterados} campo(s) atualizado(s)."
                )
                recarregar()


def _situacao(
    cadastro: Cadastro,
    usuario: Mapping[str, Any],
    registros: list[dict[str, Any]],
) -> None:
    ativos = {r["id"]: r for r in registros if r["ativo"]}
    inativos = {r["id"]: r for r in registros if not r["ativo"]}
    coluna_desativar, coluna_reativar = st.columns(2)
    with coluna_desativar:
        st.markdown("**Desativar**")
        if not ativos:
            st.caption("Não há registros ativos.")
        else:
            escolha = st.selectbox(
                "Registro a desativar", list(ativos),
                key=f"md_desativar_sel_{cadastro.chave}",
                format_func=lambda chave: _rotulo_registro(ativos[chave]),
            )
            motivo = _campo_motivo(
                f"md_desativar_motivo_{cadastro.chave}", "Motivo da desativação"
            )
            confirmar = confirmar_acao_sensivel(
                f"md_desativar_confirma_{cadastro.chave}_{escolha}",
                f"a desativação de {ativos[escolha]['codigo']}",
            )
            if st.button(
                "Desativar", key=f"md_desativar_btn_{cadastro.chave}",
                disabled=not (confirmar and _motivo_valido(motivo)),
            ):
                try:
                    desativar_registro(
                        cadastro.chave, escolha, usuario["email"], motivo=motivo
                    )
                except _ERROS_TRATADOS as erro:
                    exibir_erro_operacao(
                        logger, "Falha ao desativar registro de cadastro mestre.",
                        "Não foi possível desativar", erro,
                    )
                else:
                    st.session_state["md_mensagem"] = (
                        f"{ativos[escolha]['codigo']} desativado."
                    )
                    recarregar()
    with coluna_reativar:
        st.markdown("**Reativar**")
        if not inativos:
            st.caption("Não há registros inativos.")
        else:
            escolha_inativo = st.selectbox(
                "Registro a reativar", list(inativos),
                key=f"md_reativar_sel_{cadastro.chave}",
                format_func=lambda chave: _rotulo_registro(inativos[chave]),
            )
            motivo_reativar = _campo_motivo(
                f"md_reativar_motivo_{cadastro.chave}", "Motivo da reativação"
            )
            if st.button(
                "Reativar", key=f"md_reativar_btn_{cadastro.chave}",
                disabled=not _motivo_valido(motivo_reativar),
            ):
                try:
                    reativar_registro(
                        cadastro.chave, escolha_inativo, usuario["email"],
                        motivo=motivo_reativar,
                    )
                except _ERROS_TRATADOS as erro:
                    exibir_erro_operacao(
                        logger, "Falha ao reativar registro de cadastro mestre.",
                        "Não foi possível reativar", erro,
                    )
                else:
                    st.session_state["md_mensagem"] = (
                        f"{inativos[escolha_inativo]['codigo']} reativado."
                    )
                    recarregar()


def _carga_inicial(usuario: Mapping[str, Any]) -> None:
    st.caption(
        "Importação única a partir da planilha de controle de PPAP (abas "
        f"'{ABA_PNS}' e '{ABA_PPAP}'). Cria clientes, projetos, famílias e part "
        "numbers; as linhas vêm das referências de CN já cadastradas. Registros "
        "já existentes nunca são alterados, então a carga pode ser repetida."
    )
    arquivo = st.file_uploader(
        "Planilha de PNs (.xlsx ou .xlsm)",
        type=["xlsx", "xlsm"],
        key="md_carga_arquivo",
        max_upload_size=50,
    )
    plano = st.session_state.get("md_plano_carga")
    if arquivo is None:
        st.session_state.pop("md_plano_carga", None)
        return
    if plano is not None and plano.arquivo != arquivo.name:
        plano = None
    if st.button("Analisar planilha", key="md_carga_analisar"):
        try:
            with st.spinner("Lendo a planilha (pode levar até 1 minuto)..."):
                plano = planejar_carga(arquivo.getvalue(), arquivo.name, usuario["email"])
        except _ERROS_TRATADOS as erro:
            exibir_erro_operacao(
                logger, "Falha ao analisar planilha de carga inicial.",
                "Não foi possível analisar a planilha", erro,
            )
            return
        st.session_state["md_plano_carga"] = plano
    if plano is None:
        return

    st.markdown("**Pré-visualização**")
    st.dataframe(plano.resumo(), hide_index=True, width="stretch")
    pendencias = plano.tabela_pendencias()
    if pendencias.empty:
        st.success("Nenhuma pendência encontrada.")
    else:
        st.caption(
            "ERRO: não será importado · AVISO: importado, confira depois · "
            "AJUSTE: importado com correção automática ou decidida."
        )
        tipos = st.multiselect(
            "Mostrar pendências do tipo",
            [ERRO, AVISO, AJUSTE],
            default=[t for t in (ERRO, AVISO, AJUSTE) if t in set(pendencias["Tipo"])],
            key="md_carga_tipos",
        )
        st.dataframe(
            pendencias[pendencias["Tipo"].isin(tipos)], hide_index=True, width="stretch"
        )
    total = sum(len(plano.itens(chave)) for chave in
                ("clientes", "projetos", "familias", "linhas", "part_numbers"))
    if not total:
        st.info("Nada novo para importar: todos os registros já existem.")
        return
    confirmar = confirmar_acao_sensivel(
        "md_carga_confirma", f"a carga de {total} registro(s) nos cadastros mestres"
    )
    if st.button("Importar", key="md_carga_importar", disabled=not confirmar):
        try:
            with st.spinner("Gravando cadastros..."):
                criados = executar_carga(plano, usuario["email"])
        except _ERROS_TRATADOS as erro:
            exibir_erro_operacao(
                logger, "Falha ao executar carga inicial.",
                "Não foi possível importar (nada foi gravado)", erro,
            )
            return
        st.session_state.pop("md_plano_carga", None)
        st.session_state["md_mensagem"] = "Carga inicial concluída: " + ", ".join(
            f"{quantidade} {CADASTROS[chave].rotulo.lower()}"
            for chave, quantidade in criados.items()
        ) + "."
        recarregar()


def _sincronizar_colaboradores(usuario: Mapping[str, Any]) -> None:
    st.caption(
        "Envie a exportação do RH (aba MO, com REGISTRO, NOME, TURNO, FUNÇÃO, "
        "LÍDER, SUPERVISOR, COORDENADOR, SITUACAO). Novos são criados, mudanças "
        "atualizadas e quem saiu da lista é desativado (nunca apagado). Cidade, "
        "sexo e admissão não são importados."
    )
    arquivo = st.file_uploader(
        "Exportação do RH (.xlsx ou .xlsm)", type=["xlsx", "xlsm"],
        key="md_rh_arquivo", max_upload_size=50,
    )
    plano = st.session_state.get("md_plano_rh")
    if arquivo is None:
        st.session_state.pop("md_plano_rh", None)
        return
    if plano is not None and plano.arquivo != arquivo.name:
        plano = None
    if st.button("Analisar exportação", key="md_rh_analisar"):
        try:
            with st.spinner("Comparando com o cadastro..."):
                plano = planejar_sincronizacao(
                    arquivo.getvalue(), arquivo.name, usuario["email"]
                )
        except _ERROS_TRATADOS as erro:
            exibir_erro_operacao(
                logger, "Falha ao analisar exportação do RH.",
                "Não foi possível analisar a exportação", erro,
            )
            return
        st.session_state["md_plano_rh"] = plano
    if plano is None:
        return
    st.markdown("**Pré-visualização**")
    st.dataframe(plano.resumo(), hide_index=True, width="stretch")
    pendencias = plano.tabela_pendencias()
    if not pendencias.empty:
        st.caption(f"{len(pendencias)} pendência(s): itens com ERRO não serão importados.")
        st.dataframe(pendencias, hide_index=True, width="stretch")
    if not plano.tem_mudancas:
        st.info("O cadastro já está igual à exportação. Nada a fazer.")
        return
    confirmar = confirmar_acao_sensivel(
        "md_rh_confirma", "a sincronização do cadastro de colaboradores"
    )
    if st.button("Sincronizar", key="md_rh_executar", disabled=not confirmar):
        try:
            with st.spinner("Gravando..."):
                resultado = executar_sincronizacao(plano, usuario["email"])
        except _ERROS_TRATADOS as erro:
            exibir_erro_operacao(
                logger, "Falha ao sincronizar colaboradores.",
                "Não foi possível sincronizar (nada foi gravado)", erro,
            )
            return
        st.session_state.pop("md_plano_rh", None)
        st.session_state["md_mensagem"] = (
            "Colaboradores sincronizados: {novos} novos, {alterados} alterados, "
            "{hierarquias_alteradas} com hierarquia alterada, {reativados} "
            "reativados, {desativados} desativados.".format(**resultado)
        )
        recarregar()


def _ir_para_cadastro(chave: str) -> None:
    st.session_state["qmax_abas_cadastros"] = CADASTROS[chave].rotulo


def _sugerir_outros_cadastros(
    usuario: Mapping[str, Any], busca: str, atual: str, incluir_inativos: bool
) -> None:
    try:
        encontrados = contar_em_cadastros(
            usuario["email"], busca, incluir_inativos=incluir_inativos
        )
    except _ERROS_TRATADOS as erro:
        exibir_erro_operacao(
            logger, "Falha ao buscar em todos os cadastros.",
            "Não foi possível buscar nos outros cadastros", erro,
        )
        return
    encontrados.pop(atual, None)
    if not encontrados:
        return
    st.markdown(f"**“{busca.strip()}” foi encontrado em outros cadastros:**")
    colunas = st.columns(min(len(encontrados), 4))
    for indice, (chave, quantidade) in enumerate(encontrados.items()):
        colunas[indice % len(colunas)].button(
            f"Ver em {CADASTROS[chave].rotulo} ({quantidade})",
            key=f"md_ir_{chave}",
            on_click=_ir_para_cadastro,
            args=(chave,),
        )


# ---------------------------------------------------------------------------
# Tela
# ---------------------------------------------------------------------------


@st.fragment
def render_cadastros_mestres(usuario: Mapping[str, Any]) -> None:
    if not tem_permissao(usuario, "cadastros.ver"):
        st.error("Seu perfil não tem acesso aos cadastros mestres.")
        return
    pode_editar = tem_permissao(usuario, PERMISSAO_EDITAR)

    por_rotulo = {cadastro.rotulo: chave for chave, cadastro in CADASTROS.items()}
    chave = por_rotulo[barra_abas(list(por_rotulo), "cadastros")]
    with area_secao("cadastros", chave):
        _render_cadastro(chave, usuario, pode_editar)


def _render_cadastro(chave: str, usuario: Mapping[str, Any], pode_editar: bool) -> None:
    cadastro = CADASTROS[chave]
    if not pode_editar:
        st.caption(":material/lock: Seu perfil permite apenas consulta dos cadastros.")

    mensagem = st.session_state.pop("md_mensagem", None)
    if mensagem:
        st.success(mensagem)

    coluna_busca, coluna_inativos = st.columns([3, 1])
    # Mesma busca para todos os cadastros: trocar de cadastro mantém o termo.
    busca = coluna_busca.text_input(
        "Buscar por código ou descrição", key="md_busca",
        help="Em Part Numbers, também busca PN cliente e desenhos.",
    )
    incluir_inativos = coluna_inativos.checkbox(
        "Mostrar inativos", key=f"md_inativos_{chave}"
    )
    try:
        registros = listar_registros(
            chave, usuario["email"], incluir_inativos=incluir_inativos, busca=busca
        )
        rotulos = _carregar_rotulos(cadastro, usuario["email"], incluir_inativos=True)
    except _ERROS_TRATADOS as erro:
        exibir_erro_operacao(
            logger, "Falha ao listar cadastro mestre.",
            "Não foi possível carregar o cadastro", erro,
        )
        return

    if registros:
        st.dataframe(
            tabela_exibicao(
                cadastro, registros, rotulos, incluir_inativos=incluir_inativos
            ),
            hide_index=True,
            width="stretch",
        )
        st.caption(f"{len(registros)} registro(s).")
    else:
        st.info("Nenhum registro encontrado.")
        if busca.strip():
            _sugerir_outros_cadastros(usuario, busca, chave, incluir_inativos)

    if not pode_editar:
        return

    with st.expander("Novo registro", icon=":material/add_circle:"):
        _formulario_novo(cadastro, usuario)
    with st.expander("Editar registro", icon=":material/edit:"):
        try:
            ativos = listar_registros(chave, usuario["email"])
        except _ERROS_TRATADOS as erro:
            exibir_erro_operacao(
                logger, "Falha ao listar cadastro mestre.",
                "Não foi possível carregar o cadastro", erro,
            )
        else:
            _formulario_editar(cadastro, usuario, ativos)
    with st.expander("Desativar ou reativar", icon=":material/toggle_on:"):
        st.caption(
            "Registros nunca são apagados. Não é possível desativar um registro "
            "usado por outro cadastro ativo."
        )
        try:
            todos = listar_registros(chave, usuario["email"], incluir_inativos=True)
        except _ERROS_TRATADOS as erro:
            exibir_erro_operacao(
                logger, "Falha ao listar cadastro mestre.",
                "Não foi possível carregar o cadastro", erro,
            )
        else:
            _situacao(cadastro, usuario, todos)
    if chave == "colaboradores" and tem_permissao(usuario, PERMISSAO_SINCRONIZAR):
        with st.expander("Sincronizar com a exportação do RH", icon=":material/sync:"):
            _sincronizar_colaboradores(usuario)
    if tem_permissao(usuario, PERMISSAO_IMPORTAR):
        with st.expander("Carga inicial por planilha (somente ADMIN)", icon=":material/upload_file:"):
            _carga_inicial(usuario)


__all__ = [
    "PAINEL_CADASTROS",
    "formatar_valor",
    "render_cadastros_mestres",
    "tabela_exibicao",
]
