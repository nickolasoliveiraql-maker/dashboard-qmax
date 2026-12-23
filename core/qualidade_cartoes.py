"""Telas dos Cartões Q-MAX (Conectados com a Qualidade) — Fase G, ciclo G2."""

from __future__ import annotations

from datetime import date, timedelta
import hashlib
import logging
from typing import Any, Mapping

import pandas as pd
import streamlit as st
from sqlalchemy.exc import SQLAlchemyError

from core.auth import TAMANHO_MINIMO_MOTIVO, tem_permissao
from core.calibracao_visual import figura_contagem
from core.cartoes_visual import (
    MESES as _MESES,
    PERIODO_TUDO,
    SITUACOES,
    figura_cartoes_mes,
    figura_evolucao,
    figura_gestores,
    figura_vencidas_setor,
    filtrar_periodo,
    periodos,
)
from core.kaizen import tela_kaizen
from core.ui_feedback import confirmar_acao_sensivel, exibir_erro_operacao
from core.ui_kit import (
    COR_ATENCAO, COR_BOM, COR_CRITICO, COR_NEUTRO, COR_OBSERVAR, CONFIG_PLOTLY, area_secao,
    barra_abas, colorir, kpis, material, recarregar, rotulo_material,
)
from database.cartoes_import import (
    PERMISSAO_IMPORTAR,
    executar_importacao,
    planejar_importacao,
)
from database.cartoes_store import (
    PERMISSAO_EDITAR,
    STATUS_ABERTO,
    atualizar_cartao,
    buscar_observador,
    cancelar_cartao,
    concluir_cartao,
    criar_cartao,
    email_cobranca,
    listar_cartoes,
    registrar_cobranca,
    registrar_resposta_setor,
    versao_dados_cartoes,
)
from database.engine import url_configurada
from database.master_data import listar_registros, opcoes_referencia
from database.metas_import import executar_target, planejar_target
from database.metas_store import (
    PAPEIS,
    PAPEL_GERENTE,
    PAPEL_LIDER,
    adicionar_gestor,
    ajustar_target,
    atualizar_gestor,
    calcular_target,
    definir_meta_mensal,
    evolucao_anual,
    listar_gestores,
    versao_metas,
)


logger = logging.getLogger(__name__)

PAINEL_CARTOES = "Cartões Q-MAX"
_ERROS = (SQLAlchemyError, ValueError, PermissionError)
_ICONES_SITUACAO = {
    "VENCIDA": "Vencida", "NO PRAZO": "No prazo", "SEM PRAZO": "Sem prazo",
    "CONCLUÍDA": "Concluída", "CANCELADA": "Cancelada",
}
# Situação do cartão: cor na tabela e no título do detalhe (markdown).
_COR_SITUACAO = {"Vencida": COR_CRITICO, "No prazo": COR_BOM, "Sem prazo": COR_ATENCAO,
                 "Concluída": COR_BOM, "Cancelada": COR_NEUTRO}
_COR_MARKDOWN = {"VENCIDA": "red", "NO PRAZO": "green", "SEM PRAZO": "orange",
                 "CONCLUÍDA": "green", "CANCELADA": "gray"}
_COLUNAS_TABELA = [
    "Nº", "Situação", "Dias de atraso", "Setor", "Responsável", "Área observada",
    "Não conformidade", "Ação", "Prazo", "Cobranças", "Data", "Observador", "Líder", "Turno",
]
_COLUNAS_BUSCA = ("Observador", "Área observada", "Ação", "Responsável", "Líder")
SITUACAO_TODAS = "TODAS"
_FILTROS_SITUACAO = {
    "VENCIDA": "Vencidas", "NO PRAZO": "No prazo", "SEM PRAZO": "Sem prazo",
    "CONCLUÍDA": "Concluídas", "CANCELADA": "Canceladas", SITUACAO_TODAS: "Todas",
}

SECAO_PAINEL = "📊 Painel"
SECAO_ACOES = "📋 Tratar ações"
SECAO_METAS = "🎯 Metas"
SECAO_KAIZEN = "💡 Kaizen"
SECAO_LANCAR = "➕ Lançar cartão"
SECAO_IMPORTAR = "📥 Importar"


def _erro(contexto: str, mensagem: str, erro: Exception) -> None:
    exibir_erro_operacao(logger, contexto, mensagem, erro)


def _motivo_valido(texto: str) -> bool:
    return len((texto or "").strip()) >= TAMANHO_MINIMO_MOTIVO


def indicadores(tabela: pd.DataFrame) -> dict[str, int]:
    situacao = tabela["Situação"]
    return {
        "total": len(tabela),
        "abertos": int((tabela["Status"] == STATUS_ABERTO).sum()),
        "vencidos": int((situacao == "VENCIDA").sum()),
        "sem_prazo": int((situacao == "SEM PRAZO").sum()),
        "concluidos": int((situacao == "CONCLUÍDA").sum()),
    }


def preparar_fila(tabela: pd.DataFrame, situacao: str, hoje: date) -> pd.DataFrame:
    """Fila de trabalho: dias de atraso calculados e o mais urgente primeiro
    (vencidas e no prazo pelo prazo; sem prazo pela data; demais, recentes)."""
    fila = tabela if situacao == SITUACAO_TODAS else tabela[tabela["Situação"] == situacao]
    prazos = pd.to_datetime(fila["Prazo"], errors="coerce")
    atraso = (pd.Timestamp(hoje) - prazos).dt.days.where(fila["Situação"] == "VENCIDA")
    fila = fila.assign(**{"Dias de atraso": atraso.astype("Int64")})
    if situacao in ("VENCIDA", "NO PRAZO"):
        return fila.sort_values(["Prazo", "Nº"])
    return fila.sort_values(["Data", "Nº"], ascending=situacao == "SEM PRAZO")


def buscar_texto(tabela: pd.DataFrame, termo: str) -> pd.DataFrame:
    termo = " ".join(str(termo or "").split()).casefold()
    if not termo or tabela.empty:
        return tabela
    achou = pd.Series(False, index=tabela.index)
    for coluna in _COLUNAS_BUSCA:
        achou |= tabela[coluna].astype(str).str.casefold().str.contains(termo, regex=False)
    return tabela[achou]


@st.cache_data(ttl=600, max_entries=8, show_spinner=False)
def _cartoes_em_cache(database_url: str, versao: tuple, email: str, hoje: date) -> pd.DataFrame:
    # versao/hoje só entram na chave: mudam a cada ação e na virada do dia.
    return listar_cartoes(email)


@st.cache_data(ttl=600, max_entries=16, show_spinner=False)
def _target_em_cache(database_url: str, versao: tuple, email: str, ano: int,
                     mes: int) -> dict[str, Any]:
    return calcular_target(email, ano, mes)


@st.cache_data(ttl=600, max_entries=8, show_spinner=False)
def _evolucao_em_cache(database_url: str, versao: tuple, email: str, ano: int) -> pd.DataFrame:
    return evolucao_anual(email, ano)


def _carregar_cartoes(usuario: Mapping[str, Any]) -> pd.DataFrame | None:
    try:
        return _cartoes_em_cache(url_configurada(), versao_dados_cartoes(),
                                 usuario["email"], date.today())
    except _ERROS as erro:
        _erro("Falha ao listar cartões.", "Não foi possível carregar os cartões", erro)
        return None


# ---------------------------------------------------------------------------
# Painel
# ---------------------------------------------------------------------------


def _tela_painel(usuario: Mapping[str, Any]) -> None:
    todos = _carregar_cartoes(usuario)
    if todos is None:
        return
    if todos.empty:
        st.info("Ainda não há cartões lançados.")
        return
    hoje = date.today()
    coluna, _ = st.columns([1, 3])
    periodo = coluna.selectbox("Período (data da observação)", periodos(todos), key="cq_periodo")
    tabela = filtrar_periodo(todos, periodo, hoje)
    if tabela.empty:
        st.info("Nenhum cartão no período selecionado.")
        return
    n = indicadores(tabela)
    vencidas = tabela[tabela["Situação"] == "VENCIDA"]
    conclusao = n["concluidos"] / n["total"]
    cobradas = int((vencidas["Cobranças"] > 0).sum())
    cobranca = cobradas / len(vencidas) if len(vencidas) else 0.0
    kpis([
        {"icone": "🗂️", "rotulo": "Cartões", "valor": n["total"], "contexto": periodo.lower()},
        {"icone": "📂", "rotulo": "Ações abertas", "valor": n["abertos"],
         "contexto": "ainda sem conclusão"},
        {"icone": "🔴", "rotulo": "Vencidas", "valor": n["vencidos"],
         "contexto": "prazo já passou" if n["vencidos"] else "nenhuma em atraso",
         "tom": "alerta" if n["vencidos"] else "bom"},
        {"icone": "✉️", "rotulo": "Vencidas cobradas",
         "valor": f"{cobranca:.0%}" if n["vencidos"] else "—",
         "contexto": f"{cobradas} de {n['vencidos']} com cobrança" if n["vencidos"]
         else "nada a cobrar",
         "progresso": cobranca if n["vencidos"] else None,
         "dica": "Ações vencidas com pelo menos uma cobrança registrada ao setor."},
        {"icone": "⚪", "rotulo": "Sem prazo", "valor": n["sem_prazo"],
         "contexto": "definir o prazo com o setor", "tom": "atencao" if n["sem_prazo"] else None},
        {"icone": "✅", "rotulo": "Concluídas", "valor": f"{conclusao:.0%}",
         "contexto": f"{n['concluidos']} de {n['total']} cartões", "progresso": conclusao},
    ])
    fora = int((todos["Situação"] == "VENCIDA").sum()) - n["vencidos"]
    if fora:
        st.caption(f":material/warning: Há mais {fora} ação(ões) vencida(s) fora deste período; "
                   f"“{SECAO_ACOES.split(' ', 1)[1]}” mostra todas.")
    ativos = tabela[tabela["Situação"].isin(SITUACOES)]
    if not ativos.empty:
        st.plotly_chart(figura_cartoes_mes(ativos), width="stretch", config=CONFIG_PLOTLY,
                        key="cq_fig_mes")
    esquerda, direita = st.columns(2)
    with esquerda:
        if vencidas.empty:
            st.success("Nenhuma ação vencida no período.")
        else:
            st.plotly_chart(figura_vencidas_setor(vencidas), width="stretch",
                            config=CONFIG_PLOTLY, key="cq_fig_setor")
    contagem = (tabela["Não conformidade"].value_counts().head(10)
                .rename_axis("Não conformidade").reset_index(name="Quantidade"))
    direita.plotly_chart(
        figura_contagem(contagem, "Não conformidade", "Não conformidades mais frequentes (top 10)",
                        len(tabela), unidade="cartão(ões)"),
        width="stretch", config=CONFIG_PLOTLY, key="cq_fig_nc",
    )


# ---------------------------------------------------------------------------
# Tratar ações
# ---------------------------------------------------------------------------


def _tela_acoes(usuario: Mapping[str, Any]) -> None:
    todos = _carregar_cartoes(usuario)
    if todos is None:
        return
    if todos.empty:
        st.info("Ainda não há cartões lançados.")
        return
    hoje = date.today()
    c1, c2, c3 = st.columns([1.2, 1.2, 2])
    setor = c1.selectbox("Setor", ["Todos", *sorted(todos["Setor"].unique())], key="cq_setor")
    opcoes = [PERIODO_TUDO, *(p for p in periodos(todos) if p != PERIODO_TUDO)]
    periodo = c2.selectbox("Período", opcoes, key="cq_acoes_periodo")
    busca = c3.text_input("Buscar", placeholder="Observador, líder, área, ação ou responsável",
                          key="cq_busca")
    tabela = buscar_texto(filtrar_periodo(todos, periodo, hoje), busca)
    if setor != "Todos":
        tabela = tabela[tabela["Setor"] == setor]
    contagem = tabela["Situação"].value_counts()
    situacao = st.pills(
        "Situação", list(_FILTROS_SITUACAO), default="VENCIDA", key="cq_situacao",
        label_visibility="collapsed",
        format_func=lambda s: f"{_FILTROS_SITUACAO[s]} · "
                              f"{len(tabela) if s == SITUACAO_TODAS else int(contagem.get(s, 0))}",
    ) or SITUACAO_TODAS
    fila = preparar_fila(tabela, situacao, hoje)
    if fila.empty:
        if situacao == "VENCIDA":
            st.success("Nenhuma ação vencida para estes filtros.")
        else:
            st.info("Nenhum cartão para os filtros selecionados.")
        return
    # A chave muda com as linhas exibidas: a seleção nunca "escorrega" para
    # outro cartão depois de concluir um ou trocar o filtro.
    assinatura = hashlib.sha1(",".join(map(str, fila["Nº"])).encode()).hexdigest()[:12]
    evento = st.dataframe(
        colorir(fila[_COLUNAS_TABELA].assign(
            **{"Situação": fila["Situação"].map(_ICONES_SITUACAO)}), {"Situação": _COR_SITUACAO}),
        hide_index=True, width="stretch", on_select="rerun", selection_mode="single-row",
        key=f"cq_fila_{assinatura}",
        column_config={
            "Data": st.column_config.DateColumn("Observado em", format="DD/MM/YYYY"),
            "Prazo": st.column_config.DateColumn(format="DD/MM/YYYY"),
            "Dias de atraso": st.column_config.NumberColumn("Atraso", format="%d dias"),
        },
    )
    linhas = evento.selection.rows if evento is not None else []
    if linhas and linhas[0] < len(fila):
        _detalhe_cartao(usuario, fila.iloc[linhas[0]].to_dict())
    else:
        st.caption(":material/touch_app: Clique na caixa à esquerda de uma linha para abrir o cartão"
                   + (" e tratar a ação." if tem_permissao(usuario, PERMISSAO_EDITAR) else "."))
    st.download_button(
        "Exportar lista (CSV)", fila.to_csv(index=False, sep=";").encode("utf-8-sig"),
        file_name=f"cartoes_qmax_{hoje:%Y%m%d}.csv", mime="text/csv", key="cq_exportar",
        icon=material("download"),
    )


def _detalhe_cartao(usuario: Mapping[str, Any], cartao: Mapping[str, Any]) -> None:
    numero = int(cartao["Nº"])
    with st.container(border=True):
        atraso = cartao.get("Dias de atraso")
        st.markdown(f"#### Cartão nº {numero} · :{_COR_MARKDOWN[cartao['Situação']]}"
                    f"[{_ICONES_SITUACAO[cartao['Situação']]}]"
                    + ("" if pd.isna(atraso) else f" há {int(atraso)} dia(s)"))
        esquerda, direita = st.columns(2)
        for coluna, campos in (
            (esquerda, ("Ação", "Não conformidade", "Detalhe", "Área observada")),
            (direita, ("Setor", "Responsável", "Resposta do setor", "Evidência")),
        ):
            for campo in campos:
                if str(cartao[campo] or "").strip():
                    # st.text: o conteúdo é digitado por usuários, não é markdown.
                    coluna.caption(campo)
                    coluna.text(str(cartao[campo]))
        if cartao["Status"] == STATUS_ABERTO and tem_permissao(usuario, PERMISSAO_EDITAR):
            _acoes_cartao(usuario, cartao)


def _acoes_cartao(usuario: Mapping[str, Any], cartao: Mapping[str, Any]) -> None:
    numero = int(cartao["Nº"])
    concluir, cobrar, resposta, prazo, cancelar = st.tabs([rotulo_material(a) for a in (
        "✔ Concluir", "✉️ Cobrar setor", "💬 Resposta do setor", "📅 Prazo", "✖ Cancelar")])
    email = usuario["email"]
    with concluir:
        quando = st.date_input("Concluído em", value=date.today(), max_value=date.today(),
                               format="DD/MM/YYYY", key=f"cq_conc_data_{numero}")
        evidencia = st.text_area("Evidência da conclusão (obrigatória)",
                                 key=f"cq_conc_evid_{numero}")
        if st.button("Concluir ação", key=f"cq_conc_btn_{numero}",
                     disabled=len(evidencia.strip()) < 5):
            _executar(lambda: concluir_cartao(numero, email, evidencia=evidencia,
                                              concluido_em=quando),
                      f"Cartão {numero} concluído.", "Não foi possível concluir")
    with cobrar:
        try:
            mensagem = email_cobranca(numero, email)
        except _ERROS as erro:
            _erro("Falha ao montar e-mail de cobrança.", "Não foi possível montar o e-mail", erro)
        else:
            if not mensagem["para"]:
                st.warning("O setor não tem e-mail de cobrança cadastrado "
                           "(Cadastros Mestres › Setores). Preencha o destinatário no Outlook.")
            st.caption(f"Para: {mensagem['para'] or '—'} · Assunto: {mensagem['assunto']}")
            if cartao["Cobranças"]:
                st.caption(f"Já cobrado {int(cartao['Cobranças'])} vez(es).")
            st.link_button("1) Abrir e-mail no Outlook", mensagem["link"])
            if st.button("2) Registrar cobrança enviada", key=f"cq_cobr_{numero}"):
                _executar(lambda: registrar_cobranca(numero, email),
                          f"Cobrança do cartão {numero} registrada.",
                          "Não foi possível registrar a cobrança")
    with resposta:
        texto = st.text_area("Resposta do setor", key=f"cq_resp_{numero}")
        if st.button("Salvar resposta", key=f"cq_resp_btn_{numero}",
                     disabled=len(texto.strip()) < 3):
            _executar(lambda: registrar_resposta_setor(numero, texto, email),
                      "Resposta registrada.", "Não foi possível salvar a resposta")
    with prazo:
        atual = cartao["Prazo"] if not pd.isna(cartao["Prazo"]) else None
        novo = st.date_input("Novo prazo", value=atual or date.today() + timedelta(days=7),
                             format="DD/MM/YYYY", key=f"cq_prazo_{numero}")
        motivo = st.text_input("Motivo da alteração (obrigatório)", key=f"cq_prazo_mot_{numero}")
        if st.button("Alterar prazo", key=f"cq_prazo_btn_{numero}",
                     disabled=not _motivo_valido(motivo)):
            _executar(lambda: atualizar_cartao(numero, {"prazo": novo}, email, motivo=motivo),
                      "Prazo alterado.", "Não foi possível alterar o prazo")
    with cancelar:
        motivo_c = st.text_input("Motivo do cancelamento (obrigatório)",
                                 key=f"cq_canc_mot_{numero}")
        confirmar = confirmar_acao_sensivel(f"cq_canc_conf_{numero}",
                                            f"o cancelamento do cartão {numero}")
        if st.button("Cancelar cartão", key=f"cq_canc_btn_{numero}",
                     disabled=not (confirmar and _motivo_valido(motivo_c))):
            _executar(lambda: cancelar_cartao(numero, email, motivo=motivo_c),
                      f"Cartão {numero} cancelado.", "Não foi possível cancelar")


def _executar(acao, sucesso: str, falha: str) -> None:
    try:
        acao()
    except _ERROS as erro:
        _erro(f"Falha: {falha}.", falha, erro)
    else:
        st.session_state["cq_mensagem"] = sucesso
        recarregar()


# ---------------------------------------------------------------------------
# Lançamento
# ---------------------------------------------------------------------------


def _tela_lancar(usuario: Mapping[str, Any]) -> None:
    email = usuario["email"]
    try:
        linhas = opcoes_referencia("linhas", email)
        setores = opcoes_referencia("setores", email)
        ncs_registros = listar_registros("nao_conformidades", email)
    except _ERROS as erro:
        _erro("Falha ao carregar cadastros.", "Não foi possível carregar os cadastros", erro)
        return
    if not setores or not ncs_registros:
        st.info("Cadastre setores e não conformidades (Cadastros Mestres) ou importe "
                "o histórico do Forms antes de lançar cartões.")
        return
    ncs = {r["id"]: r["descricao"] for r in ncs_registros}
    exige = {r["id"] for r in ncs_registros if r.get("exige_descricao")}

    if st.session_state.pop("cq_limpar_matricula", False):
        st.session_state.pop("cq_matricula", None)  # antes de desenhar o campo
    matricula = st.text_input("Matrícula de quem fez a observação *", key="cq_matricula")
    observador = None
    if matricula.strip():
        try:
            observador = buscar_observador(matricula, email)
        except _ERROS as erro:
            _erro("Falha ao buscar observador.", "Não foi possível buscar a matrícula", erro)
            return
        if observador is None:
            st.warning("Matrícula não encontrada entre os colaboradores ativos. "
                       "Sincronize o cadastro com o RH se a pessoa for nova.")
        else:
            st.success(
                f"{observador['descricao']} · líder: {observador['lider_nome'] or '—'}"
                f" · turno: {observador['turno'] or '—'}"
            )
    with st.form("cq_form_lancar", clear_on_submit=True):
        col1, col2 = st.columns(2)
        data_obs = col1.date_input("Data da observação *", value=date.today(),
                                   max_value=date.today(), format="DD/MM/YYYY")
        linha = col2.selectbox("Linha (se aplicável)", [None, *linhas],
                               format_func=lambda l: "—" if l is None else linhas[l])
        area = st.text_input("Área observada * (área, posto, equipamento, célula...)")
        nc = st.selectbox("Não conformidade *", list(ncs), format_func=ncs.__getitem__)
        detalhe = st.text_input(
            "Detalhe da não conformidade (obrigatório para 'Outro')",
        )
        acao = st.text_area("Ação realizada ou planejada *")
        col3, col4, col5 = st.columns([1.3, 1.3, 1])
        setor = col3.selectbox("Setor responsável *", list(setores),
                               format_func=setores.__getitem__)
        responsavel = col4.text_input("Pessoa responsável pela ação *")
        prazo = col5.date_input("Prazo *", value=date.today() + timedelta(days=7),
                                format="DD/MM/YYYY")
        enviado = st.form_submit_button("Lançar cartão", disabled=observador is None)
    if enviado:
        if nc in exige and len(detalhe.strip()) < 5:
            st.error(f"'{ncs[nc]}' exige o detalhe da não conformidade.")
            return
        try:
            numero = criar_cartao({
                "data_observacao": data_obs, "observador_id": observador["id"],
                "area_observada": area, "linha_id": linha, "nc_id": nc,
                "detalhe_nc": detalhe, "acao": acao, "setor_id": setor,
                "responsavel_acao": responsavel, "prazo": prazo,
            }, email)
        except _ERROS as erro:
            _erro("Falha ao lançar cartão.", "Não foi possível lançar o cartão", erro)
        else:
            st.session_state["cq_mensagem"] = f"Cartão nº {numero} lançado."
            st.session_state["cq_limpar_matricula"] = True
            recarregar()


# ---------------------------------------------------------------------------
# Importação do histórico
# ---------------------------------------------------------------------------


def _tela_importar(usuario: Mapping[str, Any]) -> None:
    st.caption(
        "Importação única dos cartões do MS Forms (aba FORMS da planilha "
        "'Conectados com a QUALIDADE'). Sincronize antes o cadastro de "
        "colaboradores com o RH para ligar observadores e líderes. Cartões já "
        "importados são ignorados: a importação pode ser repetida."
    )
    arquivo = st.file_uploader("Planilha Conectados (.xlsx)", type=["xlsx", "xlsm"],
                               key="cq_imp_arquivo", max_upload_size=50)
    plano = st.session_state.get("cq_plano")
    if arquivo is None:
        st.session_state.pop("cq_plano", None)
        return
    if plano is not None and plano.arquivo != arquivo.name:
        plano = None
    if st.button("Analisar planilha", key="cq_imp_analisar"):
        try:
            with st.spinner("Lendo a aba FORMS..."):
                plano = planejar_importacao(arquivo.getvalue(), arquivo.name, usuario["email"])
        except _ERROS as erro:
            _erro("Falha ao analisar histórico.", "Não foi possível analisar a planilha", erro)
            return
        st.session_state["cq_plano"] = plano
    if plano is None:
        return
    st.dataframe(plano.resumo(), hide_index=True, width="stretch")
    pendencias = plano.tabela_pendencias()
    if not pendencias.empty:
        st.dataframe(pendencias, hide_index=True, width="stretch")
    if not plano.itens:
        st.info("Nada novo para importar.")
        return
    confirmar = confirmar_acao_sensivel(
        "cq_imp_confirma", f"a importação de {len(plano.itens)} cartão(ões)"
    )
    if st.button("Importar", key="cq_imp_executar", disabled=not confirmar):
        try:
            with st.spinner("Gravando..."):
                resultado = executar_importacao(plano, usuario["email"])
        except _ERROS as erro:
            _erro("Falha ao importar histórico.",
                  "Não foi possível importar (nada foi gravado)", erro)
            return
        st.session_state.pop("cq_plano", None)
        st.session_state["cq_mensagem"] = (
            "Histórico importado: {cartoes} cartão(ões), {setores} setor(es) e "
            "{nao_conformidades} não conformidade(s) novos no cadastro.".format(**resultado)
        )
        recarregar()


# ---------------------------------------------------------------------------
# Metas e Target
# ---------------------------------------------------------------------------


def _farol(atingimento: float) -> str:
    """Bolinha do card de KPI (o kit a troca por ícone na cor do farol)."""
    return "🔴" if atingimento < 0.8 else "🟡" if atingimento < 1 else "🟢"


def _cor_farol(atingimento: float) -> str:
    return COR_CRITICO if atingimento < 0.8 else COR_OBSERVAR if atingimento < 1 else COR_BOM


def _tela_metas(usuario: Mapping[str, Any]) -> None:
    hoje = date.today()
    editar = tem_permissao(usuario, PERMISSAO_EDITAR)
    email = usuario["email"]
    c1, c2 = st.columns(2)
    ano = c1.selectbox("Ano", [hoje.year + 1, hoje.year, hoje.year - 1], index=1, key="mt_ano")
    mes = c2.selectbox("Mês", list(range(1, 13)), index=hoje.month - 1,
                       format_func=lambda m: _MESES[m - 1], key="mt_mes")
    try:
        versao = (versao_metas(), versao_dados_cartoes())
        painel = _target_em_cache(url_configurada(), versao, email, ano, mes)
        evolucao = _evolucao_em_cache(url_configurada(), versao, email, ano)
    except _ERROS as erro:
        _erro("Falha ao calcular target.", "Não foi possível calcular o target", erro)
        return
    tabela = painel["tabela"]
    meta = painel["meta_mensal"]
    if meta is None:
        st.warning(f"A meta mensal de {ano} ainda não foi definida.")
    gerentes = tabela[tabela["Papel"] == PAPEL_GERENTE] if not tabela.empty else tabela
    realizado = int(gerentes["Realizado"].sum()) if not gerentes.empty else 0
    alvo = float(gerentes["Target"].sum()) if not gerentes.empty else float(meta or 0)
    atingimento = realizado / alvo if alvo else 0.0
    faltam = max(0, round(alvo - realizado))
    tom = "alerta" if atingimento < 0.8 else "atencao" if atingimento < 1 else "bom"
    kpis([
        {"icone": "🎯", "rotulo": "Meta do mês", "valor": round(alvo),
         "contexto": f"cartões em {_MESES[mes - 1]}/{ano}"},
        {"icone": "🗂️", "rotulo": "Realizado", "valor": realizado,
         "contexto": "equipes dos gerentes"},
        {"icone": _farol(atingimento), "rotulo": "Atingimento", "valor": f"{atingimento:.0%}",
         "contexto": "verde a partir de 100%, amarelo de 80%", "progresso": atingimento,
         "tom": tom},
        {"icone": "⏳", "rotulo": "Faltam", "valor": faltam,
         "contexto": "para fechar a meta" if faltam else "meta atingida",
         "tom": None if faltam else "bom"},
    ])
    if tabela.empty:
        st.info("Nenhum gestor cadastrado na meta.")
    else:
        rotulos = {"Gerentes": PAPEL_GERENTE, "Líderes": PAPEL_LIDER}
        aba = barra_abas(list(rotulos), "metas_papel")
        with area_secao("metas_papel", aba):
            _grupo_metas(tabela[tabela["Papel"] == rotulos[aba]])
        if evolucao["Target"].any() or evolucao["Realizado"].any():
            st.plotly_chart(figura_evolucao(evolucao, ano, hoje), width="stretch",
                            config=CONFIG_PLOTLY, key="mt_fig_evolucao")
            st.caption("Meses passados usam a M.O atual do cadastro, com os ajustes de cada mês.")
    if editar:
        _edicao_metas(usuario, ano, mes, meta, tabela)


def _grupo_metas(grupo: pd.DataFrame) -> None:
    if grupo.empty:
        st.info("Nenhum gestor neste grupo.")
        return
    st.plotly_chart(figura_gestores(grupo), width="stretch", config=CONFIG_PLOTLY,
                    key="mt_fig_gestores")
    detalhe = grupo.copy()
    cores = detalhe["Atingimento"].map(_cor_farol)
    detalhe["Atingimento"] = detalhe["Atingimento"].map(lambda v: f"{v:.0%}")
    detalhe["Target"] = detalhe.apply(
        lambda l: f"{l['Target']:.1f}" + (" (aj.)" if l["Ajustado"] else ""), axis=1
    )
    colunas = ["Gestor", "Turno", "Peso", "M.O", "Target calculado",
               "Target", "Realizado", "Pendente", "Atingimento"]
    semanais = [c for c in detalhe.columns if c.startswith(("Target S", "Realizado S"))]
    estilo = detalhe[colunas + semanais].style.apply(
        lambda _: [f"color: {c}; font-weight: 600" for c in cores], subset=["Atingimento"])
    st.dataframe(estilo, hide_index=True, width="stretch")
    st.caption(
        "Atingimento: vermelho abaixo de 80%, amarelo de 80% a 99%, verde a partir de 100%. "
        "(aj.) = target ajustado manualmente neste mês. Target = meta × (peso × M.O) ÷ soma do "
        "grupo, ou o valor ajustado. M.O = equipe ativa no RH (afastados fora). Semanas pelos "
        "dias úteis."
    )


def _importar_target(usuario: Mapping[str, Any]) -> None:
    st.caption(
        "Importação única da planilha Conectados: gerentes (1º bloco) e líderes "
        "(blocos seguintes) com peso, e a meta mensal de cada ano. Nada que já "
        "existe é sobrescrito. Sincronize antes o cadastro de colaboradores."
    )
    arquivo = st.file_uploader("Planilha Conectados (.xlsx)", type=["xlsx", "xlsm"],
                               key="mt_imp_arquivo", max_upload_size=50)
    if arquivo is None:
        st.session_state.pop("mt_plano", None)
        return
    if st.button("Analisar", key="mt_imp_analisar"):
        try:
            st.session_state["mt_plano"] = planejar_target(
                arquivo.getvalue(), arquivo.name, usuario["email"]
            )
        except _ERROS as erro:
            _erro("Falha ao ler a aba Target.", "Não foi possível ler a aba Target", erro)
            return
    plano = st.session_state.get("mt_plano")
    if plano is None or plano.arquivo != arquivo.name:
        return
    st.dataframe(plano.tabela(), hide_index=True, width="stretch")
    st.caption("Metas a criar: " + (", ".join(f"{a}: {m}" for a, m in plano.metas.items())
                                    or "nenhuma (já definidas)"))
    if st.button("Importar", key="mt_imp_executar"):
        try:
            resultado = executar_target(plano, usuario["email"])
        except _ERROS as erro:
            _erro("Falha ao importar target.", "Não foi possível importar", erro)
            return
        st.session_state.pop("mt_plano", None)
        st.session_state["cq_mensagem"] = (
            f"Importados {resultado['gestores']} gestor(es) e {resultado['metas']} meta(s)."
        )
        recarregar()


def _edicao_metas(usuario, ano, mes, meta, tabela) -> None:
    email = usuario["email"]
    with st.expander(f"Meta mensal de {ano}", icon=material("edit")):
        nova = st.number_input("Meta mensal (cartões/mês)", min_value=1, step=1,
                               value=int(meta or 1), key=f"mt_meta_{ano}")
        motivo = st.text_input("Motivo (obrigatório)", key=f"mt_meta_mot_{ano}")
        if st.button("Salvar meta", key=f"mt_meta_btn_{ano}", disabled=not _motivo_valido(motivo)):
            _executar(lambda: definir_meta_mensal(ano, nova, email, motivo=motivo),
                      "Meta salva.", "Não foi possível salvar a meta")
    if not tabela.empty:
        with st.expander(f"Ajustar target de {_MESES[mes - 1]}/{ano}", icon=material("tune")):
            por_id = {int(l["id"]): l for l in tabela.to_dict("records")}
            alvo = st.selectbox(
                "Gestor", list(por_id), key="mt_aj_gestor",
                format_func=lambda i: f"{por_id[i]['Gestor']} ({por_id[i]['Papel']}) · "
                                      f"calculado {por_id[i]['Target calculado']:.1f}",
            )
            valor = st.number_input("Target do mês", min_value=0.0, step=1.0,
                                    value=float(por_id[alvo]["Target"]), key=f"mt_aj_val_{alvo}")
            motivo = st.text_input("Motivo (obrigatório)", key=f"mt_aj_mot_{alvo}")
            col_salvar, col_remover = st.columns(2)
            if col_salvar.button("Salvar ajuste", key=f"mt_aj_btn_{alvo}",
                                 disabled=not _motivo_valido(motivo)):
                _executar(lambda: ajustar_target(ano, mes, alvo, valor, email, motivo=motivo),
                          "Target ajustado.", "Não foi possível ajustar o target")
            if por_id[alvo]["Ajustado"] and col_remover.button(
                "Voltar ao calculado", key=f"mt_aj_rem_{alvo}",
                disabled=not _motivo_valido(motivo),
            ):
                _executar(lambda: ajustar_target(ano, mes, alvo, None, email, motivo=motivo),
                          "Ajuste removido.", "Não foi possível remover o ajuste")
    if tem_permissao(usuario, PERMISSAO_IMPORTAR):
        with st.expander("Importar gestores e metas da aba Target Gerência (ADMIN)",
                         icon=material("upload_file")):
            _importar_target(usuario)
    with st.expander("Gestores da meta", icon=material("groups")):
        try:
            gestores = listar_gestores(email)
        except _ERROS as erro:
            _erro("Falha ao listar gestores.", "Não foi possível listar os gestores", erro)
            return
        if not gestores.empty:
            st.dataframe(gestores.drop(columns="id"), hide_index=True, width="stretch")
        st.markdown("**Incluir gestor**")
        c1, c2, c3 = st.columns([1.2, 1, 0.8])
        matricula = c1.text_input("Matrícula", key="mt_novo_mat")
        papel = c2.selectbox("Papel", PAPEIS, key="mt_novo_papel")
        peso = c3.number_input("Peso", min_value=0.5, value=2.0, step=0.5, key="mt_novo_peso")
        pessoa = None
        if matricula.strip():
            try:
                pessoa = buscar_observador(matricula, email)
            except _ERROS as erro:
                _erro("Falha ao buscar gestor.", "Não foi possível buscar a matrícula", erro)
            st.caption(pessoa["descricao"] if pessoa else "Matrícula não encontrada.")
        if st.button("Incluir", key="mt_novo_btn", disabled=pessoa is None):
            _executar(lambda: adicionar_gestor(pessoa["id"], papel, peso, email),
                      f"{pessoa['descricao']} incluído(a).", "Não foi possível incluir")
        if not gestores.empty:
            st.markdown("**Alterar peso ou retirar da meta**")
            gestor_por_id = {int(l["id"]): l for l in gestores.to_dict("records")}
            alvo = st.selectbox("Gestor", list(gestor_por_id), key="mt_alt_gestor",
                                format_func=lambda i: f"{gestor_por_id[i]['Gestor']} ({gestor_por_id[i]['Papel']})"
                                + ("" if gestor_por_id[i]["Ativo"] else " · fora da meta"))
            c1, c2 = st.columns(2)
            novo_peso = c1.number_input("Novo peso", min_value=0.5, step=0.5,
                                        value=float(gestor_por_id[alvo]["Peso"]), key=f"mt_alt_peso_{alvo}")
            motivo = c2.text_input("Motivo (obrigatório)", key=f"mt_alt_mot_{alvo}")
            b1, b2 = st.columns(2)
            if b1.button("Salvar peso", key=f"mt_alt_btn_{alvo}", disabled=not _motivo_valido(motivo)):
                _executar(lambda: atualizar_gestor(alvo, email, motivo=motivo, peso=novo_peso),
                          "Peso alterado.", "Não foi possível alterar")
            ativo = bool(gestor_por_id[alvo]["Ativo"])
            if b2.button("Retirar da meta" if ativo else "Recolocar na meta",
                         key=f"mt_alt_sit_{alvo}", disabled=not _motivo_valido(motivo)):
                _executar(lambda: atualizar_gestor(alvo, email, motivo=motivo, ativo=not ativo),
                          "Situação alterada.", "Não foi possível alterar")


# ---------------------------------------------------------------------------
# Tela
# ---------------------------------------------------------------------------


def secoes_cartoes(usuario: Mapping[str, Any]) -> list[str]:
    secoes = [SECAO_PAINEL, SECAO_ACOES, SECAO_METAS]
    if tem_permissao(usuario, "kaizen.ver"):
        secoes.append(SECAO_KAIZEN)
    if tem_permissao(usuario, PERMISSAO_EDITAR):
        secoes.append(SECAO_LANCAR)
    if tem_permissao(usuario, PERMISSAO_IMPORTAR):
        secoes.append(SECAO_IMPORTAR)
    return secoes


_TELAS = {
    SECAO_PAINEL: _tela_painel,
    SECAO_ACOES: _tela_acoes,
    SECAO_METAS: _tela_metas,
    SECAO_KAIZEN: tela_kaizen,
    SECAO_LANCAR: _tela_lancar,
    SECAO_IMPORTAR: _tela_importar,
}


@st.fragment
def _conteudo_cartoes(usuario: Mapping[str, Any]) -> None:
    mensagem = st.session_state.pop("cq_mensagem", None)
    secao = barra_abas(secoes_cartoes(usuario), "cartoes",
                       gestao=(SECAO_LANCAR, SECAO_IMPORTAR))
    if mensagem:
        st.success(mensagem)
    with area_secao("cartoes", secao):
        _TELAS[secao](usuario)


def render_cartoes(usuario: Mapping[str, Any]) -> None:
    if not tem_permissao(usuario, "cartoes.ver"):
        st.error("Seu perfil não tem acesso aos Cartões Q-MAX.")
        return
    _conteudo_cartoes(usuario)


__all__ = [
    "PAINEL_CARTOES", "buscar_texto", "indicadores", "preparar_fila", "render_cartoes",
    "secoes_cartoes",
]
