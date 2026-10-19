from __future__ import annotations

from datetime import date, datetime
from io import BytesIO
import logging
from typing import Any
import zipfile

import openpyxl
import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
import streamlit as st
from sqlalchemy.exc import SQLAlchemyError

from database.calibration_store import (
    PAPEIS_AUDITORIA,
    autenticar_usuario,
    criar_usuario,
    exportar_dataframe_csv,
    exportar_dataframe_excel,
    listar_usuarios,
    usuario_ativo,
)
from database.cn_store import (
    CRITICIDADES,
    ETAPAS_CN,
    atualizar_cn,
    atualizar_etapa,
    carregar_auditoria,
    carregar_cns,
    carregar_notificacoes,
    carregar_responsaveis,
    confirmar_recebimento,
    criar_cn,
    data_para_iso,
    importar_cns,
    marcar_notificacao_lida,
    processar_escalonamentos,
    registrar_alerta_importacao,
    salvar_responsavel,
    atualizar_cn,
)


logger = logging.getLogger(__name__)

_COLUNAS_ETAPAS = dict(zip(ETAPAS_CN, "GHIJKLMNOP"))
_COLUNAS_IMPORTACAO = {
    "numero_cn": 0,
    "familia": 1,
    "descricao": 2,
    "codigo_linha": 3,
    "codigo_cn": 4,
    "resumo_modificacao": 5,
    "observacao": 16,
    "status_legado": 17,
}


def _valor_texto(valor: Any) -> str:
    return "" if valor is None else str(valor).strip()


def analisar_planilha_cns(conteudo: bytes) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    try:
        workbook = openpyxl.load_workbook(
            BytesIO(conteudo),
            data_only=True,
            read_only=True,
        )
    except (
        OSError,
        ValueError,
        zipfile.BadZipFile,
        openpyxl.utils.exceptions.InvalidFileException,
    ) as erro:
        raise ValueError("O arquivo não é uma planilha Excel válida.") from erro
    try:
        nome_controle = "CONTROLE DE CN'S 2026"
        if nome_controle not in workbook.sheetnames:
            raise ValueError(f"A planilha deve conter a aba '{nome_controle}'.")
        if "Planilha1" not in workbook.sheetnames:
            raise ValueError("A planilha deve conter a aba de referência 'Planilha1'.")
        ws = workbook[nome_controle]
        apoio = workbook["Planilha1"]
        linhas_apoio = list(
            apoio.iter_rows(min_row=1, max_col=4, values_only=True)
        )
        st.session_state["_referencias_cns"] = {
            "familias": sorted(
                {
                    _valor_texto(linha[0])
                    for linha in linhas_apoio
                    if _valor_texto(linha[0])
                }
            ),
            "descricoes": sorted(
                {
                    _valor_texto(linha[2])
                    for linha in linhas_apoio
                    if _valor_texto(linha[2])
                }
            ),
            "codigo_linha": {
                _valor_texto(linha[2]).casefold(): _valor_texto(linha[3])
                for linha in linhas_apoio
                if _valor_texto(linha[2])
            },
        }
        linha_por_descricao = {
            _valor_texto(linha[2]).casefold(): _valor_texto(linha[3])
            for linha in linhas_apoio
            if _valor_texto(linha[2])
        }
        registros: list[dict[str, Any]] = []
        alertas: list[dict[str, Any]] = []
        for numero_linha, linha in enumerate(
            ws.iter_rows(min_row=3, max_col=18, values_only=True),
            start=3,
        ):
            valores = list(linha)
            if not any(valor is not None for valor in valores):
                continue
            codigo = _valor_texto(valores[_COLUNAS_IMPORTACAO["codigo_cn"]])
            if not codigo:
                continue
            descricao = _valor_texto(valores[_COLUNAS_IMPORTACAO["descricao"]])
            registro: dict[str, Any] = {
                campo: _valor_texto(valores[indice])
                for campo, indice in _COLUNAS_IMPORTACAO.items()
                if campo not in {"status_legado"}
            }
            registro["numero_cn"] = _valor_texto(
                valores[_COLUNAS_IMPORTACAO["numero_cn"]]
            ) or codigo
            registro["codigo_linha"] = linha_por_descricao.get(
                descricao.casefold(), ""
            )
            if not registro["codigo_linha"]:
                alertas.append(
                    {
                        "numero_cn": registro["numero_cn"],
                        "coluna": "D",
                        "linha": numero_linha,
                        "detalhe": (
                            f"Linha {numero_linha}, coluna D: descrição "
                            f"'{descricao}' não encontrada na Planilha1 coluna C."
                        ),
                    }
                )
            registro["responsavel_email"] = ""
            datas: dict[str, str] = {}
            for etapa, letra in _COLUNAS_ETAPAS.items():
                indice_coluna = ord(letra) - ord("A")
                data, alerta = data_para_iso(valores[indice_coluna], letra, numero_linha)
                datas[etapa] = data
                if alerta:
                    alertas.append(
                        {
                            "numero_cn": registro["numero_cn"],
                            "coluna": letra,
                            "linha": numero_linha,
                            "detalhe": alerta,
                        }
                    )
            registro["etapas"] = datas
            registros.append(registro)
        return registros, alertas
    finally:
        workbook.close()


def _usuario_autenticado() -> dict[str, Any] | None:
    sessao = st.session_state.get("_usuario_gestao_cns")
    if not isinstance(sessao, dict):
        return None
    try:
        usuario = usuario_ativo(sessao["email"])
    except SQLAlchemyError as erro:
        logger.exception("Falha ao validar sessão da Gestão de CN's.")
        st.error(f"Não foi possível validar sua sessão: {erro}")
        return None
    if usuario is None:
        st.session_state.pop("_usuario_gestao_cns", None)
        return None
    st.session_state["_usuario_gestao_cns"] = usuario
    return usuario


def _render_autenticacao() -> dict[str, Any] | None:
    usuario = _usuario_autenticado()
    if usuario is not None:
        return usuario
    st.subheader("Acesso à Gestão de CN's")
    entrar, solicitar = st.tabs(["Entrar", "Solicitar acesso"])
    with entrar:
        with st.form("login_gestao_cns"):
            email = st.text_input("E-mail", key="login_cns_email")
            senha = st.text_input("Senha", type="password", key="login_cns_senha")
            enviado = st.form_submit_button("Entrar", type="primary")
        if enviado:
            try:
                usuario = autenticar_usuario(email, senha)
            except (ValueError, SQLAlchemyError) as erro:
                logger.exception("Falha na autenticação da Gestão de CN's.")
                st.error(f"Não foi possível autenticar: {erro}")
            else:
                if usuario is None:
                    st.error("Credenciais inválidas ou solicitação ainda não aprovada.")
                else:
                    st.session_state["_usuario_gestao_cns"] = usuario
                    st.rerun()
    with solicitar:
        with st.form("solicitar_acesso_cns"):
            nome = st.text_input("Nome completo", key="solicitar_cns_nome")
            novo_email = st.text_input("E-mail corporativo", key="solicitar_cns_email")
            senha_nova = st.text_input(
                "Senha (mínimo 12 caracteres)",
                type="password",
                key="solicitar_cns_senha",
            )
            confirmar = st.text_input(
                "Confirme a senha",
                type="password",
                key="solicitar_cns_confirmar_senha",
            )
            enviado = st.form_submit_button("Enviar solicitação")
        if enviado:
            if senha_nova != confirmar:
                st.error("As senhas não coincidem.")
            else:
                try:
                    criar_usuario(nome, novo_email, senha_nova)
                except (ValueError, SQLAlchemyError) as erro:
                    logger.exception("Falha ao solicitar acesso à Gestão de CN's.")
                    st.error(f"Não foi possível solicitar acesso: {erro}")
                else:
                    st.success("Solicitação registrada para aprovação.")
    try:
        usuarios = listar_usuarios()
    except SQLAlchemyError as erro:
        logger.exception("Falha ao consultar usuários da Gestão de CN's.")
        st.error(f"Não foi possível consultar usuários: {erro}")
    else:
        if usuarios.empty:
            st.info(
                "Ainda não existe administrador. No ambiente local, crie o primeiro "
                "administrador com `python -m database.provision_calibration_admin`."
            )
    return None


def _formatar_data(valor: Any) -> date | None:
    if valor is None or pd.isna(valor) or str(valor).upper() == "NA":
        return None
    try:
        return date.fromisoformat(str(valor)[:10])
    except ValueError:
        return None


def _figura_contagem(dataframe: pd.DataFrame, coluna: str, titulo: str) -> Any:
    contagem = (
        dataframe[coluna].fillna("Não informado").astype(str).value_counts().rename_axis(coluna).reset_index(name="CNs")
    )
    return px.bar(
        contagem,
        x=coluna,
        y="CNs",
        title=titulo,
        color=coluna,
        color_discrete_sequence=["#e99a2b", "#4da3ff", "#2ecc71", "#b07ce8", "#f06f68"],
    ).update_layout(
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)",
        font_color="#f7f9fc",
        showlegend=False,
        margin=dict(l=15, r=15, t=50, b=20),
    )


def _gerar_dashboard(dataframe: pd.DataFrame) -> None:
    st.subheader("Dashboard executivo")
    if dataframe.empty:
        st.info("Cadastre uma CN ou importe a planilha para iniciar o acompanhamento.")
        return
    pendentes = dataframe["status_confirmacao"].fillna("PENDENTE").eq("PENDENTE")
    criticas = dataframe["criticidade"].eq("Alta")
    criticas_atrasadas = criticas & dataframe["status"].eq("ATRASADO")
    total = len(dataframe)
    implementadas = dataframe["status"].eq("IMPLEMENTADO")
    programadas = dataframe["status"].eq("PROGRAMADO")
    atrasadas = dataframe["status"].eq("ATRASADO")
    kpis = st.columns(6)
    for coluna, titulo, valor in zip(
        kpis,
        (
            "Total CNs",
            "Implementadas",
            "Programadas",
            "Atrasadas",
            "Pendentes Confirmação",
            "CNs Críticas",
        ),
        (
            total,
            int(implementadas.sum()),
            int(programadas.sum()),
            int(atrasadas.sum()),
            int(pendentes.sum()),
            int(criticas.sum()),
        ),
    ):
        coluna.metric(titulo, valor)
    etapas_dados = [
        (registro["numero_cn"], etapa)
        for registro in dataframe.to_dict("records")
        for etapa in (registro.get("etapas") or [])
    ]
    etapas_df = pd.DataFrame(
        [
            {
                "CN": numero,
                "Etapa": etapa["etapa"],
                "Status": etapa["status_calculado"],
                "Data planejada": _formatar_data(etapa["data_planejada"]),
                "Data conclusão": _formatar_data(etapa["data_conclusao"]),
            }
            for numero, etapa in etapas_dados
        ]
    )
    if not etapas_df.empty:
        etapas_vencidas = etapas_df[etapas_df["Status"] == "ATRASADO"]
        atrasos_por_etapa = (
            etapas_vencidas["Etapa"].value_counts().rename_axis("Etapa").reset_index(name="Atrasos")
        )
        concluido = etapas_df["Data conclusão"].notna()
        duracoes = (
            pd.to_datetime(etapas_df.loc[concluido, "Data conclusão"])
            - pd.to_datetime(etapas_df.loc[concluido, "Data planejada"])
        ).dt.days.dropna()
        conclusoes_cn = []
        aderentes = []
        for registro in dataframe.to_dict("records"):
            finalizadas = [
                etapa
                for etapa in (registro.get("etapas") or [])
                if etapa.get("data_conclusao")
            ]
            if not finalizadas:
                continue
            primeira_data = pd.to_datetime(registro["data_criacao"], errors="coerce")
            ultima_data = max(
                pd.to_datetime(etapa["data_conclusao"], errors="coerce")
                for etapa in finalizadas
            )
            if pd.notna(primeira_data) and pd.notna(ultima_data):
                conclusoes_cn.append((ultima_data - primeira_data).days)
            for etapa in finalizadas:
                planejada = _formatar_data(etapa.get("data_planejada"))
                real = _formatar_data(etapa.get("data_conclusao"))
                if planejada is not None:
                    aderentes.append(real <= planejada)
        lead_time = sum(conclusoes_cn) / len(conclusoes_cn) if conclusoes_cn else None
        aderencia_total = sum(aderentes) / len(aderentes) * 100 if aderentes else 0.0
        col_lead, col_aderencia = st.columns(2)
        col_lead.metric("Lead Time Médio", f"{lead_time:.1f} dias" if lead_time is not None else "—")
        col_aderencia.metric("Aderência ao prazo", f"{aderencia_total:.1f}%")
        col_criticas = st.columns(1)[0]
        col_criticas.metric("CNs críticas atrasadas", int(criticas_atrasadas.sum()))
    graficos = st.columns(2)
    with graficos[0]:
        st.plotly_chart(_figura_contagem(dataframe, "familia", "CNs por Família"), use_container_width=True)
    with graficos[1]:
        st.plotly_chart(_figura_contagem(dataframe, "descricao", "CNs por Descrição"), use_container_width=True)
    graficos = st.columns(2)
    with graficos[0]:
        st.plotly_chart(_figura_contagem(dataframe, "responsavel_email", "CNs por Responsável"), use_container_width=True)
    with graficos[1]:
        st.plotly_chart(_figura_contagem(dataframe, "status", "CNs por Status"), use_container_width=True)
    graficos = st.columns(2)
    with graficos[0]:
        if not etapas_df.empty:
            st.plotly_chart(_figura_contagem(etapas_vencidas, "Etapa", "Etapas mais atrasadas"), use_container_width=True)
    with graficos[1]:
        implementacoes = []
        for registro in dataframe.loc[implementadas].to_dict("records"):
            datas_conclusao = [
                pd.to_datetime(etapa.get("data_conclusao"), errors="coerce")
                for etapa in (registro.get("etapas") or [])
                if etapa.get("data_conclusao")
            ]
            if datas_conclusao:
                implementacoes.append(
                    {"Mês": max(datas_conclusao).to_period("M").strftime("%Y-%m")}
                )
        implementadas_por_mes = pd.DataFrame(implementacoes, columns=["Mês"])
        if not implementadas_por_mes.empty:
            st.plotly_chart(
                _figura_contagem(implementadas_por_mes, "Mês", "Implementações por mês"),
                use_container_width=True,
            )


def _filtrar_cns(dataframe: pd.DataFrame) -> pd.DataFrame:
    if dataframe.empty:
        return dataframe
    st.subheader("Filtros rápidos")
    filtrado = dataframe
    opcoes = (
        ("Família", "familia", "filtro_cns_familia"),
        ("Descrição", "descricao", "filtro_cns_descricao"),
        ("Código CN", "codigo_cn", "filtro_cns_codigo"),
        ("Responsável", "responsavel_email", "filtro_cns_responsavel"),
        ("Status", "status", "filtro_cns_status"),
        ("Criticidade", "criticidade", "filtro_cns_criticidade"),
    )
    for inicio in (0, 3):
        controles = st.columns(3)
        for controle, (rotulo, campo, chave) in zip(controles, opcoes[inicio : inicio + 3]):
            valores = sorted(dataframe[campo].dropna().astype(str).unique())
            escolhido = controle.selectbox(rotulo, ["Todos", *valores], key=chave)
            if escolhido != "Todos":
                filtrado = filtrado[filtrado[campo].astype(str) == escolhido]
    datas = pd.to_datetime(filtrado["data_criacao"], errors="coerce").dt.date
    periodo = st.date_input(
        "Data de criação",
        value=(date.today().replace(day=1), date.today()),
        key="filtro_cns_data",
    )
    if isinstance(periodo, tuple) and len(periodo) == 2:
        filtrado = filtrado[datas.between(periodo[0], periodo[1])]
    etapas_por_cn = {
        f"{registro.numero_cn} · {etapa['etapa']}": etapa["etapa"]
        for registro in filtrado.itertuples(index=False)
        for etapa in (registro.etapas or [])
    }
    etapa = st.selectbox(
        "Etapa",
        ["Todas", *sorted(set(etapas_por_cn.values()))],
        key="filtro_cns_etapa",
    )
    if etapa != "Todas":
        filtrado = filtrado[
            filtrado["etapas"].apply(
                lambda etapas: any(item["etapa"] == etapa for item in (etapas or []))
            )
        ]
    pesquisa = st.text_input(
        "Pesquisar em resumo e observação",
        key="pesquisa_textual_cns",
    ).strip()
    if pesquisa:
        mascara = (
            filtrado["resumo_modificacao"].fillna("").astype(str).str.contains(pesquisa, case=False, regex=False)
            | filtrado["observacao"].fillna("").astype(str).str.contains(pesquisa, case=False, regex=False)
        )
        filtrado = filtrado[mascara]
    return filtrado


def _dataframe_exibicao(dataframe: pd.DataFrame) -> pd.DataFrame:
    campos = {
        "numero_cn": "Número CN",
        "codigo_cn": "Código CN",
        "familia": "Família",
        "descricao": "Descrição",
        "codigo_linha": "Código Linha",
        "resumo_modificacao": "Resumo da Modificação",
        "observacao": "Observação",
        "status": "Status",
        "responsavel_email": "Responsável",
        "criticidade": "Criticidade",
        "status_confirmacao": "Confirmação",
        "data_criacao": "Data Criação",
        "data_atualizacao": "Data Atualização",
        "usuario_criacao": "Usuário Criação",
    }
    return dataframe[list(campos)].rename(columns=campos)


def _tela_cadastro(usuario: dict[str, Any], responsaveis: pd.DataFrame, dataframe: pd.DataFrame) -> None:
    st.subheader("Cadastrar CN")
    if responsaveis.empty:
        st.warning("Cadastre um responsável ativo antes de criar uma CN.")
        return
    opcoes_resp = {
        f"{linha.usuario} · {linha.email} · {linha.setor}": linha.email
        for linha in responsaveis.itertuples(index=False)
    }
    referencias = st.session_state.get("_referencias_cns", {})
    familias = sorted(
        set(referencias.get("familias", []))
        | (set(dataframe["familia"].dropna().astype(str)) if not dataframe.empty else set())
    )
    descricoes = sorted(
        set(referencias.get("descricoes", []))
        | (set(dataframe["descricao"].dropna().astype(str)) if not dataframe.empty else set())
    )
    mapa_linhas = referencias.get("codigo_linha", {})
    if not mapa_linhas and not dataframe.empty:
        mapa_linhas = {
            str(linha.descricao).casefold(): str(linha.codigo_linha or "")
            for linha in dataframe.dropna(subset=["descricao"])
            .drop_duplicates("descricao")
            .itertuples(index=False)
        }
    with st.form("form_cadastro_cn", clear_on_submit=True):
        c1, c2, c3 = st.columns(3)
        numero = c1.text_input("Número CN *")
        codigo = c2.text_input("Código CN *")
        familia = c3.selectbox("Família *", familias) if familias else c3.text_input("Família *")
        descricao = c1.selectbox("Descrição *", descricoes) if descricoes else c1.text_input("Descrição *")
        codigo_linha = mapa_linhas.get(str(descricao).casefold(), "")
        c2.text_input(
            "Código Linha (automático)",
            value=codigo_linha,
            disabled=True,
            help="Derivado da descrição selecionada na planilha de referência.",
        )
        responsavel_label = c3.selectbox("Responsável *", list(opcoes_resp))
        resumo = st.text_area("Resumo da Modificação")
        observacao = st.text_area("Observação")
        criticidade = st.selectbox("Criticidade", CRITICIDADES, index=1)
        st.caption("Informe somente prazos. A conclusão real deve ser registrada separadamente no acompanhamento.")
        etapas: dict[str, dict[str, Any]] = {}
        with st.expander("Prazos das etapas"):
            for etapa in ETAPAS_CN:
                d1, d2 = st.columns([1, 2])
                prazo = d1.date_input(
                    f"{etapa} — prazo (opcional)",
                    value=None,
                    key=f"novo_prazo_{etapa}",
                )
                responsavel_etapa = d2.selectbox(
                    f"Responsável — {etapa}",
                    list(opcoes_resp),
                    key=f"novo_responsavel_{etapa}",
                )
                etapas[etapa] = {
                    "data_planejada": prazo,
                    "responsavel_email": opcoes_resp[responsavel_etapa],
                }
        enviado = st.form_submit_button("Criar CN", type="primary")
    if enviado:
        dados = {
            "numero_cn": numero,
            "codigo_cn": codigo,
            "familia": familia,
            "descricao": descricao,
            "codigo_linha": codigo_linha,
            "responsavel_email": opcoes_resp[responsavel_label],
            "resumo_modificacao": resumo,
            "observacao": observacao,
            "criticidade": criticidade,
        }
        try:
            criar_cn(dados, etapas, usuario["email"])
        except (ValueError, SQLAlchemyError, PermissionError) as erro:
            logger.exception("Falha ao cadastrar CN.")
            st.error(f"Não foi possível cadastrar a CN: {erro}")
        else:
            st.success("CN criada. Uma notificação de confirmação foi enviada ao responsável.")
            st.rerun()


def _tela_importacao(usuario: dict[str, Any], responsaveis: pd.DataFrame) -> None:
    st.subheader("Importar planilha de CN's")
    arquivo = st.file_uploader(
        "Selecione a planilha Controle de CN's 2026 (.xlsm ou .xlsx)",
        type=["xlsm", "xlsx"],
        key="importar_planilha_cns",
    )
    if arquivo is None:
        st.info("Serão importados dados a partir da linha 3 da aba CONTROLE DE CN'S 2026.")
        return
    try:
        registros, alertas = analisar_planilha_cns(arquivo.getvalue())
    except (ValueError, OSError) as erro:
        st.error(str(erro))
        return
    if responsaveis.empty:
        st.warning("Cadastre pelo menos um responsável antes de importar.")
        return
    opcoes_resp = {
        f"{linha.usuario} · {linha.email} · {linha.setor}": linha.email
        for linha in responsaveis.itertuples(index=False)
    }
    st.caption(
        f"{len(registros)} registro(s) válido(s) encontrados. "
        "As datas serão tratadas exclusivamente como prazos; nenhuma etapa será marcada como concluída pela planilha."
    )
    if alertas:
        st.warning(f"{len(alertas)} célula(s) com data inválida ou múltiplas datas. Os detalhes serão registrados na auditoria.")
        st.dataframe(
            pd.DataFrame(alertas).rename(
                columns={"numero_cn": "CN", "coluna": "Coluna", "linha": "Linha", "detalhe": "Detalhe"}
            ),
            hide_index=True,
            use_container_width=True,
        )
    responsavel_label = st.selectbox(
        "Responsável inicial para CNs importadas",
        list(opcoes_resp),
        key="responsavel_importacao_cns",
    )
    if st.button("Importar CNs", type="primary", key="botao_importar_cns"):
        responsavel = opcoes_resp[responsavel_label]
        for registro in registros:
            registro["responsavel_email"] = responsavel
        try:
            resultado = importar_cns(registros, usuario["email"])
            for alerta in alertas:
                registrar_alerta_importacao(
                    usuario["email"],
                    alerta["numero_cn"],
                    alerta["coluna"],
                    alerta["linha"],
                    alerta["detalhe"],
                )
        except (ValueError, SQLAlchemyError, PermissionError) as erro:
            logger.exception("Falha ao importar planilha de CN's.")
            st.error(f"Não foi possível importar a planilha: {erro}")
        else:
            st.success(
                f"Importação concluída: {resultado['novas']} nova(s), "
                f"{resultado['duplicadas']} duplicada(s) ignorada(s). "
                f"{len(alertas)} alerta(s) de célula auditado(s)."
            )


def _tela_acompanhamento(
    usuario: dict[str, Any],
    responsaveis: pd.DataFrame,
    dataframe: pd.DataFrame,
) -> None:
    st.subheader("Acompanhamento e cronograma")
    filtrado = _filtrar_cns(dataframe)
    st.dataframe(_dataframe_exibicao(filtrado), hide_index=True, use_container_width=True)
    if filtrado.empty:
        return
    opcoes = {
        f"{linha.numero_cn} · {linha.codigo_cn} · {linha.familia}": int(linha.id)
        for linha in filtrado.itertuples(index=False)
    }
    rotulo_cn = st.selectbox("CN para acompanhar", list(opcoes), key="cn_selecionada_acompanhamento")
    registro = dataframe[dataframe["id"] == opcoes[rotulo_cn]].iloc[0]
    if (
        registro["responsavel_email"].casefold() == usuario["email"].casefold()
        and registro["status_confirmacao"] == "PENDENTE"
    ):
        if st.button("☑ Confirmo Recebimento", type="primary", key=f"confirmar_cn_{registro['id']}"):
            try:
                confirmar_recebimento(int(registro["id"]), usuario["email"])
            except (ValueError, PermissionError, SQLAlchemyError) as erro:
                logger.exception("Falha ao confirmar recebimento da CN.")
                st.error(f"Não foi possível confirmar o recebimento: {erro}")
            else:
                st.success("Recebimento confirmado e registrado.")
                st.rerun()
    etapas = registro["etapas"] or []
    timeline = pd.DataFrame(
        [
            {
                "Etapa": etapa["etapa"],
                "Status": etapa["status_calculado"],
                "Responsável": etapa["responsavel_email"],
                "Prazo": _formatar_data(etapa["data_planejada"]),
                "Conclusão real": _formatar_data(etapa["data_conclusao"]),
            }
            for etapa in etapas
        ]
    )
    st.markdown("**Timeline das etapas**")
    figura_timeline = go.Figure()
    status_cores = {
        "PENDENTE": "#95a5a6",
        "EM ANDAMENTO": "#4da3ff",
        "CONCLUÍDO": "#2ecc71",
        "ATRASADO": "#f06f68",
    }
    for status, cor in status_cores.items():
        selecionadas = [linha for linha in timeline.to_dict("records") if linha["Status"] == status]
        if selecionadas:
            for campo_data, simbolo, nome in (
                ("Prazo", "diamond", "Prazo"),
                ("Conclusão real", "circle", "Conclusão real"),
            ):
                pontos = [linha for linha in selecionadas if linha[campo_data] is not None]
                if pontos:
                    figura_timeline.add_trace(
                        go.Scatter(
                            x=[linha[campo_data] for linha in pontos],
                            y=[linha["Etapa"] for linha in pontos],
                            mode="markers",
                            name=f"{nome} · {status}",
                            marker=dict(color=cor, symbol=simbolo, size=11),
                            text=[linha["Responsável"] for linha in pontos],
                            hovertemplate="%{y}<br>%{x|%d/%m/%Y}<br>%{text}<extra></extra>",
                        )
                    )
    figura_timeline.update_layout(
        xaxis_title="Data",
        yaxis_title="Etapa",
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)",
        font_color="#f7f9fc",
        height=420,
        margin=dict(l=15, r=15, t=20, b=20),
    )
    st.plotly_chart(figura_timeline, use_container_width=True)
    st.dataframe(timeline, hide_index=True, use_container_width=True)
    if responsaveis.empty:
        return
    labels = {
        f"{linha.usuario} · {linha.email}": linha.email
        for linha in responsaveis.itertuples(index=False)
    }
    etapa_selecionada = st.selectbox(
        "Editar etapa",
        ETAPAS_CN,
        key=f"etapa_editar_{registro['id']}",
    )
    etapa_atual = next((etapa for etapa in etapas if etapa["etapa"] == etapa_selecionada), {})
    prazo_atual = _formatar_data(etapa_atual.get("data_planejada"))
    conclusao_atual = _formatar_data(etapa_atual.get("data_conclusao"))
    atual_email = etapa_atual.get("responsavel_email")
    responsaveis_etapa = list(labels.values())
    idx_email = (
        responsaveis_etapa.index(atual_email)
        if atual_email in responsaveis_etapa
        else 0
    )
    pode_editar_etapa = (
        usuario["perfil"] in PAPEIS_AUDITORIA
        or atual_email.casefold() == usuario["email"].casefold()
    )
    if pode_editar_etapa:
        with st.form(f"editar_etapa_cn_{registro['id']}"):
            p1, p2, p3 = st.columns(3)
            prazo = p1.date_input(
                "Data planejada (prazo)",
                value=prazo_atual,
                key=f"prazo_editar_{registro['id']}_{etapa_selecionada}",
            )
            conclusao = p2.date_input(
                "Data real de conclusão",
                value=conclusao_atual,
                key=f"conclusao_editar_{registro['id']}_{etapa_selecionada}",
            )
            resp_email = p3.selectbox(
                "Responsável pela etapa",
                responsaveis_etapa,
                index=idx_email,
                format_func=lambda email: next(
                    (nome for nome, valor in labels.items() if valor == email),
                    email,
                ),
                key=f"responsavel_editar_{registro['id']}_{etapa_selecionada}",
            )
            salvar = st.form_submit_button("Salvar etapa")
        if salvar:
            try:
                atualizar_etapa(
                    int(registro["id"]),
                    etapa_selecionada,
                    prazo,
                    conclusao,
                    resp_email,
                    usuario["email"],
                )
            except (ValueError, SQLAlchemyError, PermissionError) as erro:
                logger.exception("Falha ao atualizar etapa da CN.")
                st.error(f"Não foi possível atualizar a etapa: {erro}")
            else:
                st.success("Etapa atualizada.")
                st.rerun()
    else:
        st.info("Somente o responsável designado ou os perfis ADMIN/QUALIDADE podem editar esta etapa.")
    if usuario["perfil"] in PAPEIS_AUDITORIA:
        with st.expander("Editar dados gerais da CN"):
            responsavel_map = {
                f"{linha.usuario} · {linha.email}": linha.email
                for linha in responsaveis.itertuples(index=False)
            }
            responsavel_labels = list(responsavel_map)
            atual_resp = registro["responsavel_email"]
            atual_idx = next(
                (
                    index
                    for index, label in enumerate(responsavel_labels)
                    if responsavel_map[label] == atual_resp
                ),
                0,
            )
            with st.form(f"editar_dados_cn_{registro['id']}"):
                familia = st.text_input("Família", value=registro["familia"])
                descricao = st.text_input("Descrição", value=registro["descricao"])
                codigo_linha = st.text_input(
                    "Código Linha",
                    value=registro["codigo_linha"],
                    disabled=True,
                )
                codigo_cn = st.text_input("Código CN", value=registro["codigo_cn"])
                resumo = st.text_area(
                    "Resumo da Modificação", value=registro["resumo_modificacao"]
                )
                observacao = st.text_area("Observação", value=registro["observacao"])
                responsavel = st.selectbox(
                    "Responsável",
                    responsavel_labels,
                    index=atual_idx,
                    key=f"responsavel_geral_cn_{registro['id']}",
                )
                criticidade = st.selectbox(
                    "Criticidade",
                    CRITICIDADES,
                    index=CRITICIDADES.index(registro["criticidade"]),
                    key=f"criticidade_cn_{registro['id']}",
                )
                salvar_dados = st.form_submit_button("Salvar dados da CN")
            if salvar_dados:
                linha_automatica = st.session_state.get("_referencias_cns", {}).get(
                    "codigo_linha", {}
                ).get(descricao.casefold(), codigo_linha)
                try:
                    atualizar_cn(
                        int(registro["id"]),
                        {
                            "familia": familia,
                            "descricao": descricao,
                            "codigo_linha": linha_automatica,
                            "codigo_cn": codigo_cn,
                            "resumo_modificacao": resumo,
                            "observacao": observacao,
                            "responsavel_email": responsavel_map[responsavel],
                            "criticidade": criticidade,
                        },
                        usuario["email"],
                    )
                except (ValueError, SQLAlchemyError, PermissionError) as erro:
                    logger.exception("Falha ao editar dados gerais da CN.")
                    st.error(f"Não foi possível atualizar a CN: {erro}")
                else:
                    st.success("Dados da CN atualizados.")
                    st.rerun()


def _tela_responsaveis(usuario: dict[str, Any]) -> None:
    st.subheader("Cadastro de responsáveis")
    try:
        usuarios = listar_usuarios("ATIVO")
        existentes = carregar_responsaveis()
    except SQLAlchemyError as erro:
        logger.exception("Falha ao carregar responsáveis.")
        st.error(f"Não foi possível carregar usuários e responsáveis: {erro}")
        return
    if usuario["perfil"] not in PAPEIS_AUDITORIA:
        st.info("Somente os perfis ADMIN e QUALIDADE podem manter o cadastro de responsáveis.")
    else:
        disponiveis = usuarios[
            ~usuarios["email"].astype(str).str.casefold().isin(
                existentes["email"].astype(str).str.casefold()
            )
        ] if not usuarios.empty and not existentes.empty else usuarios
        if disponiveis.empty:
            st.info("Não há usuários ativos sem cadastro de setor.")
        else:
            escolhas = {
                f"{linha.nome} · {linha.email}": linha
                for linha in disponiveis.itertuples(index=False)
            }
            with st.form("form_cadastro_responsavel_cn"):
                selecao = st.selectbox("Usuário ativo", list(escolhas))
                setor = st.text_input("Setor")
                salvar = st.form_submit_button("Cadastrar responsável")
            if salvar:
                selecionado = escolhas[selecao]
                try:
                    salvar_responsavel(
                        selecionado.nome,
                        selecionado.email,
                        setor,
                        usuario["email"],
                    )
                except (ValueError, SQLAlchemyError) as erro:
                    logger.exception("Falha ao cadastrar responsável CN.")
                    st.error(f"Não foi possível salvar o responsável: {erro}")
                else:
                    st.success("Responsável cadastrado.")
                    st.rerun()
    st.dataframe(existentes.rename(columns={"usuario": "Usuário", "email": "E-mail", "setor": "Setor"}), hide_index=True, use_container_width=True)


def _tela_auditoria(usuario: dict[str, Any]) -> None:
    if usuario["perfil"] not in PAPEIS_AUDITORIA:
        st.error("Seu perfil não tem permissão para acessar a Auditoria CN.")
        return
    st.subheader("📜 Auditoria CN")
    try:
        auditoria = carregar_auditoria()
    except SQLAlchemyError as erro:
        logger.exception("Falha ao consultar auditoria das CNs.")
        st.error(f"Não foi possível carregar a auditoria: {erro}")
        return
    if not auditoria.empty:
        filtros = st.columns(4)
        for controle, campo in zip(filtros, ("CN", "Usuário", "Campo", "Tipo Alteração")):
            valores = sorted(auditoria[campo].dropna().astype(str).unique())
            selecionado = controle.selectbox(
                campo,
                ["Todos", *valores],
                key=f"filtro_auditoria_cn_{campo}",
            )
            if selecionado != "Todos":
                auditoria = auditoria[auditoria[campo].astype(str) == selecionado]
        periodo = st.date_input(
            "Período",
            value=(date.today().replace(day=1), date.today()),
            key="periodo_auditoria_cns",
        )
        if isinstance(periodo, tuple) and len(periodo) == 2:
            datas = pd.to_datetime(auditoria["Data/Hora"], errors="coerce")
            auditoria = auditoria[
                datas.dt.date.between(periodo[0], periodo[1])
            ]
    st.dataframe(auditoria, hide_index=True, use_container_width=True)
    e1, e2 = st.columns(2)
    e1.download_button(
        "Exportar Excel",
        exportar_dataframe_excel(auditoria, "Auditoria CN"),
        "auditoria_cns.xlsx",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        key="exportar_auditoria_cns_excel",
    )
    e2.download_button(
        "Exportar CSV",
        exportar_dataframe_csv(auditoria),
        "auditoria_cns.csv",
        "text/csv",
        key="exportar_auditoria_cns_csv",
    )


def _tela_notificacoes(usuario: dict[str, Any]) -> None:
    st.subheader("Central de notificações")
    try:
        notificacoes = carregar_notificacoes(usuario["email"])
    except SQLAlchemyError as erro:
        logger.exception("Falha ao carregar notificações das CNs.")
        st.error(f"Não foi possível carregar as notificações: {erro}")
        return
    if notificacoes.empty:
        st.info("Não há notificações para este usuário.")
        return
    st.dataframe(
        notificacoes[["Tipo", "CN", "Notificação", "Data/Hora", "Lida"]],
        hide_index=True,
        use_container_width=True,
    )
    nao_lidas = notificacoes[notificacoes["Lida"] == 0]
    if not nao_lidas.empty:
        opcoes = {
            f"{linha.Tipo} · CN {linha.CN} · {linha.Notificação}": int(linha.id)
            for linha in nao_lidas.itertuples(index=False)
        }
        escolhido = st.selectbox("Marcar como lida", list(opcoes), key="notificacao_cns_lida")
        if st.button("Marcar notificação como lida", key="marcar_notificacao_cns_lida"):
            try:
                marcar_notificacao_lida(opcoes[escolhido], usuario["email"])
            except SQLAlchemyError as erro:
                logger.exception("Falha ao marcar notificação como lida.")
                st.error(f"Não foi possível atualizar a notificação: {erro}")
            else:
                st.rerun()


@st.fragment(run_every="60s")
def _processar_escalonamentos_periodicamente() -> None:
    try:
        notificacoes_criadas = processar_escalonamentos()
    except SQLAlchemyError as erro:
        logger.exception("Falha ao processar escalonamentos de CN.")
        st.error(f"Não foi possível processar os lembretes das CNs: {erro}")
    else:
        if notificacoes_criadas:
            st.toast(
                f"{notificacoes_criadas} nova(s) notificação(ões) de CN disponível(is)."
            )


def render_gestao_cns() -> None:
    st.markdown("## 📋 Gestão de CN's")
    usuario = _render_autenticacao()
    if usuario is None:
        return
    topo, sair = st.columns([4, 1])
    topo.caption(f"Sessão: {usuario['nome']} · Perfil {usuario['perfil']}")
    if sair.button("Sair", key="sair_gestao_cns", use_container_width=True):
        st.session_state.pop("_usuario_gestao_cns", None)
        st.rerun()
    try:
        dataframe = carregar_cns()
        responsaveis = carregar_responsaveis()
    except SQLAlchemyError as erro:
        logger.exception("Falha ao inicializar a Gestão de CN's.")
        st.error(f"Não foi possível carregar os dados das CNs: {erro}")
        return
    _processar_escalonamentos_periodicamente()
    opcoes = [
        "Dashboard",
        "Acompanhamento",
        "Notificações",
    ]
    if usuario["perfil"] in PAPEIS_AUDITORIA:
        opcoes.extend(
            ["Cadastrar CN", "Importar planilha", "Responsáveis", "📜 Auditoria CN"]
        )
    menu = st.radio(
        "Menu Gestão de CN's",
        opcoes,
        horizontal=True,
        key="menu_gestao_cns",
        label_visibility="collapsed",
    )
    if menu == "Dashboard":
        _gerar_dashboard(dataframe)
    elif menu == "Acompanhamento":
        _tela_acompanhamento(usuario, responsaveis, dataframe)
    elif menu == "Cadastrar CN":
        _tela_cadastro(usuario, responsaveis, dataframe)
    elif menu == "Importar planilha":
        _tela_importacao(usuario, responsaveis)
    elif menu == "Responsáveis":
        _tela_responsaveis(usuario)
    elif menu == "Notificações":
        _tela_notificacoes(usuario)
    elif menu == "📜 Auditoria CN":
        _tela_auditoria(usuario)


__all__ = ["analisar_planilha_cns", "render_gestao_cns"]
