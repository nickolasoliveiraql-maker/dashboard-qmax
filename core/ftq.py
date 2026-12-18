"""Telas do FTQ — painel de engenharia, saneamento e importação."""

from __future__ import annotations

from datetime import date, datetime, timedelta
import logging
from typing import Any, Mapping

import pandas as pd
import plotly.express as px
import streamlit as st
from sqlalchemy.exc import SQLAlchemyError

from core.auth import tem_permissao
from core.ftq_analise import (
    indicadores,
    pareto,
    pares_invertidos,
    processo_operador,
    ranking_pontos,
    surtos,
    tempo_deteccao,
    tendencia_diaria,
)
from core.ui_feedback import confirmar_acao_sensivel, exibir_erro_operacao
from database.ftq_store import (
    PENDENCIA_DEFEITO,
    PENDENCIA_OPERADOR,
    PENDENCIA_PRODUTO,
    PERMISSAO_IMPORTAR,
    PERMISSAO_OPERADOR,
    PERMISSAO_SANEAR,
    buscar_colaboradores,
    candidatos_operador,
    carregar_registros,
    criar_defeito,
    desfazer_ignorado,
    executar_importacao,
    ignorar_texto,
    listar_ignorados,
    pendencias_agrupadas,
    planejar_importacao,
    registrar_alias,
)
from database.master_data import CATEGORIAS_6M, CRITICIDADES_DEFEITO, opcoes_referencia


logger = logging.getLogger(__name__)
PAINEL_FTQ = "FTQ"
_ERROS = (SQLAlchemyError, ValueError, PermissionError)
_CORES = {"paper_bgcolor": "rgba(0,0,0,0)", "plot_bgcolor": "rgba(0,0,0,0)",
          "font_color": "#f7f9fc"}


def _erro(contexto: str, mensagem: str, erro: Exception) -> None:
    exibir_erro_operacao(logger, contexto, mensagem, erro)


def _barra(tabela: pd.DataFrame, coluna: str, titulo: str):
    figura = px.bar(tabela.iloc[::-1], x="Defeitos", y=coluna, orientation="h",
                    text="Defeitos", title=titulo, color_discrete_sequence=["#e99a2b"])
    figura.update_layout(height=max(280, 34 * len(tabela) + 90), yaxis_title=None,
                         margin=dict(l=10, r=10, t=50, b=10), **_CORES)
    st.plotly_chart(figura, width="stretch")


# ---------------------------------------------------------------------------
# Filtros e painéis
# ---------------------------------------------------------------------------


def _filtrar(usuario: Mapping[str, Any]) -> pd.DataFrame | None:
    hoje = date.today()
    c1, c2, c3, c4 = st.columns([1.6, 1.6, 1, 1])
    periodo = c1.date_input(
        "Período (lançamento FTQ)",
        value=(hoje.replace(day=1) - timedelta(days=45), hoje),
        format="DD/MM/YYYY", key="ftq_periodo",
    )
    if not isinstance(periodo, tuple) or len(periodo) != 2:
        st.info("Escolha a data inicial e a final.")
        return None
    inicio, fim = periodo
    try:
        dados = carregar_registros(
            usuario["email"],
            inicio=datetime.combine(inicio, datetime.min.time()),
            fim=datetime.combine(fim + timedelta(days=1), datetime.min.time()),
        )
    except _ERROS as erro:
        _erro("Falha ao carregar FTQ.", "Não foi possível carregar os registros de FTQ", erro)
        return None
    if dados.empty:
        st.info("Nenhum registro de FTQ no período. Importe a exportação do sistema de teste.")
        return None
    produtos = c2.multiselect("Produto / linha", sorted(dados["produto"].unique()),
                              key="ftq_produtos")
    turno = c3.selectbox("Turno", ["Todos", *sorted(dados["turno"].unique())], key="ftq_turno")
    local = c4.selectbox("Local de detecção", ["Todos", *sorted(dados["local_deteccao"].unique())],
                         key="ftq_local")
    if produtos:
        dados = dados[dados["produto"].isin(produtos)]
    if turno != "Todos":
        dados = dados[dados["turno"] == turno]
    if local != "Todos":
        dados = dados[dados["local_deteccao"] == local]
    for coluna, (rotulo, valor) in zip(st.columns(5), indicadores(dados).items()):
        coluna.metric(rotulo, valor)
    st.caption("Sem a quantidade produzida não há FTQ % / PPM: os indicadores são contagens.")
    return dados


def _painel(dados: pd.DataFrame) -> None:
    tendencia = tendencia_diaria(dados)
    figura = px.bar(tendencia, x="Dia", y="Defeitos", color="turno", title="Defeitos por dia",
                    color_discrete_sequence=["#e99a2b", "#4da3ff", "#95a5a6"])
    figura.update_layout(height=320, margin=dict(l=10, r=10, t=50, b=10),
                         legend_title_text="Turno", **_CORES)
    st.plotly_chart(figura, width="stretch")
    esquerda, direita = st.columns(2)
    with esquerda:
        _barra(pareto(dados, "defeito"), "defeito", "Pareto de defeitos")
        _barra(pareto(dados, "posto"), "posto", "Postos com mais defeitos")
    with direita:
        _barra(pareto(dados, "produto"), "produto", "Por produto / linha")
        _barra(pareto(dados, "conector"), "conector", "Conectores com mais defeitos")
    st.markdown("#### TOP 3 por produto")
    for produto in pareto(dados, "produto", top=3)["produto"]:
        grupo = dados[dados["produto"] == produto]
        with st.expander(f"{produto} — {len(grupo)} defeito(s)"):
            colunas = st.columns(3)
            for coluna, campo, titulo in zip(colunas, ("defeito", "posto", "conector"),
                                             ("Defeito", "Posto", "Conector")):
                coluna.markdown(f"**{titulo}**")
                coluna.dataframe(pareto(grupo, campo, top=3), hide_index=True, width="stretch")


def _engenharia(dados: pd.DataFrame) -> None:
    st.markdown("#### Pontos do chicote com mais defeitos (conector × cavidade × circuito)")
    st.dataframe(ranking_pontos(dados), hide_index=True, width="stretch")
    st.markdown("#### Inversões recorrentes — candidatas a poka-yoke")
    minimo = st.slider("Repetições mínimas do mesmo par", 2, 10, 2, key="ftq_inv_min")
    pares = pares_invertidos(dados, minimo)
    if pares.empty:
        st.info("Nenhum par de circuitos invertido se repetiu no período.")
    else:
        st.dataframe(pares, hide_index=True, width="stretch")
        st.caption("Mesmo par trocado várias vezes, em postos ou operadores diferentes, "
                   "indica causa de produto/processo (ex.: conectores iguais, cores próximas).")


def _radar(dados: pd.DataFrame) -> None:
    limite = st.slider("Ocorrências no mesmo dia e turno", 2, 10, 3, key="ftq_surto_lim")
    tabela = surtos(dados, limite)
    if tabela.empty:
        st.success("Nenhum surto no período com esse limite.")
        return
    st.warning(f"{len(tabela)} combinação(ões) de produto + posto + conector + defeito "
               f"com {limite} ou mais ocorrências no mesmo dia/turno.")
    st.dataframe(tabela, hide_index=True, width="stretch",
                 column_config={"Primeira": st.column_config.DatetimeColumn(format="HH:mm"),
                                "Última": st.column_config.DatetimeColumn(format="HH:mm")})
    st.button("⚡ Gerar ação de contenção", disabled=True, key="ftq_contencao",
              help="Disponível no próximo ciclo, com a central de ações (qa_acoes).")


def _processo_operador(dados: pd.DataFrame) -> None:
    st.caption(
        "Hipótese, não julgamento: vários operadores errando o mesmo ponto sugere "
        "problema de posto/instrução; um operador concentrando o erro sugere "
        "treinamento. Sem a produção por pessoa há viés de exposição. Nomes visíveis "
        "só para ADMIN/QUALIDADE (LGPD)."
    )
    minimo = st.slider("Erros mínimos no posto + conector", 3, 20, 5, key="ftq_po_min")
    tabela = processo_operador(dados, minimo)
    if tabela.empty:
        st.info("Nenhum posto + conector com erros suficientes para concluir.")
        return
    st.dataframe(tabela, hide_index=True, width="stretch")


def _tempo(dados: pd.DataFrame) -> None:
    tabela = tempo_deteccao(dados)
    st.caption("Tempo entre a montagem (OCORRIDO) e a captura no teste (LANÇAMENTO FTQ). "
               "Mediana e p90; registros sem OCORRIDO ou com tempo negativo ficam de fora.")
    st.dataframe(tabela, hide_index=True, width="stretch")
    validos = dados.dropna(subset=["tempo_deteccao_minutos"])
    if not validos.empty:
        figura = px.box(validos.assign(Horas=validos["tempo_deteccao_minutos"] / 60),
                        x="produto", y="Horas", color="turno", points=False,
                        title="Distribuição do tempo até detecção")
        figura.update_layout(height=380, xaxis_title=None, legend_title_text="Turno", **_CORES)
        st.plotly_chart(figura, width="stretch")


def _registros(dados: pd.DataFrame) -> None:
    colunas = [c for c in (
        "data_deteccao", "jit", "produto", "posto", "turno", "local_deteccao", "defeito",
        "conector", "cav1_numero", "cav1_circuitos", "cav2_numero", "cav2_circuitos",
        "operador", "tempo_deteccao_minutos", "status_saneamento",
    ) if c in dados.columns]
    st.dataframe(dados[colunas], hide_index=True, width="stretch")
    st.download_button("⬇️ Exportar (CSV)",
                       dados[colunas].to_csv(index=False, sep=";").encode("utf-8-sig"),
                       file_name="ftq.csv", mime="text/csv", key="ftq_exportar")


# ---------------------------------------------------------------------------
# Saneamento e importação
# ---------------------------------------------------------------------------


def _saneamento(usuario: Mapping[str, Any]) -> None:
    email = usuario["email"]
    try:
        pendencias = pendencias_agrupadas(email)
    except _ERROS as erro:
        _erro("Falha ao listar pendências.", "Não foi possível listar as pendências", erro)
        return
    _ignorados(email)
    if pendencias.empty:
        st.success("Nenhuma pendência de saneamento. ✓")
        return
    st.caption(
        "Cada correção vale para todos os registros com o mesmo texto e para as "
        "próximas importações. Postos são criados sozinhos quando o produto é ligado."
    )
    st.dataframe(pendencias, hide_index=True, width="stretch")
    acionaveis = pendencias[
        pendencias["Pendência"].isin([PENDENCIA_PRODUTO, PENDENCIA_DEFEITO, PENDENCIA_OPERADOR])
        & ~pendencias["Texto"].str.startswith("(")
    ]
    if acionaveis.empty:
        st.info("As pendências restantes vêm vazias da exportação e não têm como ser ligadas.")
        return
    opcoes = {f"{l['Pendência']} · {l['Texto']} ({l['Registros']})": (l["Pendência"], l["Texto"])
              for l in acionaveis.to_dict("records")}
    escolha = st.selectbox("Resolver", list(opcoes), key="ftq_san_escolha")
    tipo, texto = opcoes[escolha]

    def salvar(alias_tipo, alvo):
        try:
            mudaram = registrar_alias(alias_tipo, texto, alvo, email)
        except _ERROS as erro:
            _erro("Falha no saneamento.", "Não foi possível salvar", erro)
        else:
            st.session_state["ftq_mensagem"] = f"'{texto}' ligado: {mudaram} registro(s) atualizados."
            st.rerun()

    if tipo == PENDENCIA_PRODUTO:
        produtos = opcoes_referencia("produtos", email)
        alvo = st.selectbox(f"'{texto}' corresponde a qual produto de linha?", list(produtos),
                            format_func=produtos.__getitem__, key=f"ftq_san_prod_{texto}")
        if st.button("Ligar produto", key=f"ftq_san_prod_btn_{texto}"):
            salvar("PRODUTO", alvo)
    elif tipo == PENDENCIA_DEFEITO:
        defeitos = opcoes_referencia("defeitos", email)
        modo = st.radio("Como resolver", ["Criar este defeito no cadastro",
                                          "Ligar a um defeito existente"],
                        horizontal=True, key=f"ftq_san_def_modo_{texto}")
        if modo.startswith("Criar"):
            c1, c2 = st.columns(2)
            categoria = c1.selectbox("Categoria (6M)", CATEGORIAS_6M, key=f"ftq_san_cat_{texto}")
            criticidade = c2.selectbox("Criticidade", CRITICIDADES_DEFEITO,
                                       key=f"ftq_san_crit_{texto}")
            if st.button("Criar defeito", key=f"ftq_san_def_btn_{texto}"):
                try:
                    mudaram = criar_defeito(texto, categoria, criticidade, email)
                except _ERROS as erro:
                    _erro("Falha ao criar defeito.", "Não foi possível criar o defeito", erro)
                else:
                    st.session_state["ftq_mensagem"] = (
                        f"Defeito '{texto}' criado: {mudaram} registro(s) atualizados.")
                    st.rerun()
        elif defeitos:
            alvo = st.selectbox("Defeito", list(defeitos), format_func=defeitos.__getitem__,
                                key=f"ftq_san_def_alvo_{texto}")
            if st.button("Ligar defeito", key=f"ftq_san_def_lig_{texto}"):
                salvar("DEFEITO", alvo)
    else:
        _resolver_operador(texto, email, salvar)

    _ignorar(tipo, texto, email)


def _descrever_pessoa(pessoa: Mapping[str, Any]) -> str:
    situacao = "" if pessoa.get("ativo", True) else " · desligado"
    return (f"{pessoa['descricao']} · mat. {pessoa['codigo']} · {pessoa['area'] or '—'} · "
            f"{pessoa['turno'] or '—'}{situacao}")


def _resolver_operador(texto: str, email: str, salvar) -> None:
    try:
        candidatos = candidatos_operador(texto, email)
    except _ERROS as erro:
        _erro("Falha ao buscar colaboradores.", "Não foi possível buscar", erro)
        return
    termo = st.text_input(
        "Buscar por parte do nome ou matrícula (inclui desligados)",
        key=f"ftq_san_busca_{texto}", placeholder="ex.: ANA PIT, 4481",
        help="Cada palavra é o começo de uma palavra do nome. Útil para apelidos e "
             "sobrenomes abreviados na exportação.",
    )
    if termo.strip():
        try:
            candidatos = buscar_colaboradores(termo, email)
        except _ERROS as erro:
            _erro("Falha ao buscar colaboradores.", "Não foi possível buscar", erro)
            return
    if not candidatos:
        st.warning(
            "Ninguém encontrado. Tente só o primeiro nome ou a matrícula acima; se não "
            "for possível identificar, use **Não identificável** abaixo."
        )
        return
    por_id = {c["id"]: c for c in candidatos}
    alvo = st.selectbox(f"Quem é '{texto}'?", list(por_id), key=f"ftq_san_op_{texto}",
                        format_func=lambda i: _descrever_pessoa(por_id[i]))
    if st.button("Ligar colaborador", key=f"ftq_san_op_btn_{texto}", type="primary"):
        salvar("OPERADOR", alvo)


_TIPO_ALIAS = {PENDENCIA_PRODUTO: "PRODUTO", PENDENCIA_DEFEITO: "DEFEITO",
               PENDENCIA_OPERADOR: "OPERADOR"}


def _ignorar(tipo: str, texto: str, email: str) -> None:
    st.divider()
    st.caption(
        "Não dá para identificar? Marque como **não identificável**: o texto para de ser "
        "cobrado (agora e nas próximas importações), os registros continuam em todos os "
        "gráficos — só sem esse vínculo — e dá para desfazer depois."
    )
    if st.button("🚫 Não identificável — parar de cobrar", key=f"ftq_san_ign_{tipo}_{texto}"):
        try:
            mudaram = ignorar_texto(_TIPO_ALIAS[tipo], texto, email)
        except _ERROS as erro:
            _erro("Falha no saneamento.", "Não foi possível marcar", erro)
        else:
            st.session_state["ftq_mensagem"] = (
                f"'{texto}' marcado como não identificável: {mudaram} registro(s) saíram "
                "das pendências.")
            st.rerun()


def _ignorados(email: str) -> None:
    try:
        tabela = listar_ignorados(email)
    except _ERROS as erro:
        _erro("Falha ao listar marcações.", "Não foi possível listar", erro)
        return
    if tabela.empty:
        return
    with st.expander(f"🚫 Marcados como não identificáveis ({len(tabela)})"):
        st.dataframe(tabela, hide_index=True, width="stretch",
                     column_config={"Marcado em": st.column_config.DatetimeColumn(
                         format="DD/MM/YYYY HH:mm")})
        opcoes = {f"{l['Tipo'].lower()} · {l['Texto']}": (l["Tipo"], l["Texto"])
                  for l in tabela.to_dict("records")}
        escolha = st.selectbox("Voltar a cobrar", list(opcoes), key="ftq_san_desfazer")
        if st.button("↩️ Desfazer marcação", key="ftq_san_desfazer_btn"):
            tipo, texto = opcoes[escolha]
            try:
                mudaram = desfazer_ignorado(tipo, texto, email)
            except _ERROS as erro:
                _erro("Falha no saneamento.", "Não foi possível desfazer", erro)
            else:
                st.session_state["ftq_mensagem"] = (
                    f"'{texto}' volta a ser cobrado: {mudaram} registro(s) reavaliados.")
                st.rerun()


def _importar(usuario: Mapping[str, Any]) -> None:
    st.caption(
        "Envie a exportação do sistema de teste (colunas JIT, LINHA, POSTO, PN CLIENTE, "
        "LANÇAMENTO FTQ, LOCAL, DEFEITO, CONECTOR, CAV. 1, CAV. 2, QUEM REGISTROU, QUEM "
        "ERROU, TURNO, OCORRIDO). Pode reenviar arquivos que se sobrepõem: registros já "
        "importados são ignorados. Turno 0 é deduzido pelo horário (1º 05:30–15:18; 2º "
        "a partir das 15:18)."
    )
    arquivo = st.file_uploader("Exportação de FTQ (.xlsx)", type=["xlsx", "xlsm"],
                               key="ftq_imp_arquivo", max_upload_size=50)
    if arquivo is None:
        st.session_state.pop("ftq_plano", None)
        return
    if st.button("Analisar", key="ftq_imp_analisar"):
        try:
            with st.spinner("Lendo e conferindo com os cadastros..."):
                st.session_state["ftq_plano"] = planejar_importacao(
                    arquivo.getvalue(), arquivo.name, usuario["email"])
        except _ERROS as erro:
            _erro("Falha ao analisar FTQ.", "Não foi possível analisar o arquivo", erro)
            return
    plano = st.session_state.get("ftq_plano")
    if plano is None or plano.arquivo != arquivo.name:
        return
    st.dataframe(plano.resumo(), hide_index=True, width="stretch")
    if not plano.novos:
        st.info("Nada novo para importar.")
        return
    confirmar = confirmar_acao_sensivel("ftq_imp_confirma",
                                        f"a importação de {len(plano.novos)} registro(s)")
    if st.button("Importar", key="ftq_imp_executar", disabled=not confirmar):
        try:
            with st.spinner("Gravando..."):
                resultado = executar_importacao(plano, usuario["email"])
        except _ERROS as erro:
            _erro("Falha ao importar FTQ.", "Não foi possível importar (nada foi gravado)", erro)
            return
        st.session_state.pop("ftq_plano", None)
        st.session_state["ftq_mensagem"] = (
            f"{resultado['registros']} registro(s) importados; "
            f"{resultado['postos_criados']} posto(s) criados no cadastro.")
        st.rerun()


# ---------------------------------------------------------------------------
# Tela
# ---------------------------------------------------------------------------


def render_ftq(usuario: Mapping[str, Any]) -> None:
    if not tem_permissao(usuario, "ftq.ver"):
        st.error("Seu perfil não tem acesso ao FTQ.")
        return
    mensagem = st.session_state.pop("ftq_mensagem", None)
    if mensagem:
        st.success(mensagem)
    secoes = ["📊 Painel", "🔧 Engenharia", "🚨 Radar de surtos", "⏱ Tempo até detecção",
              "📄 Registros"]
    if tem_permissao(usuario, PERMISSAO_OPERADOR):
        secoes.insert(3, "👥 Processo × Operador")
    if tem_permissao(usuario, PERMISSAO_SANEAR):
        secoes.append("🧹 Saneamento")
    if tem_permissao(usuario, PERMISSAO_IMPORTAR):
        secoes.append("📥 Importar")
    secao = st.radio("Seção", secoes, horizontal=True, key="ftq_secao",
                     label_visibility="collapsed")
    if secao == "🧹 Saneamento":
        _saneamento(usuario)
        return
    if secao == "📥 Importar":
        _importar(usuario)
        return
    dados = _filtrar(usuario)
    if dados is None or dados.empty:
        return
    {
        "📊 Painel": _painel, "🔧 Engenharia": _engenharia, "🚨 Radar de surtos": _radar,
        "👥 Processo × Operador": _processo_operador, "⏱ Tempo até detecção": _tempo,
        "📄 Registros": _registros,
    }[secao](dados)


__all__ = ["PAINEL_FTQ", "render_ftq"]
