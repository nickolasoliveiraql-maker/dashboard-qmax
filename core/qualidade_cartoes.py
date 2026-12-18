"""Telas dos Cartões Q-MAX (Conectados com a Qualidade) — Fase G, ciclo G2."""

from __future__ import annotations

from datetime import date, timedelta
import logging
from typing import Any, Mapping

import pandas as pd
import streamlit as st
from sqlalchemy.exc import SQLAlchemyError

from core.auth import TAMANHO_MINIMO_MOTIVO, tem_permissao
from core.ui_feedback import confirmar_acao_sensivel, exibir_erro_operacao
from database.cartoes_import import (
    PERMISSAO_IMPORTAR,
    executar_importacao,
    planejar_importacao,
)
from database.cartoes_store import (
    PERMISSAO_EDITAR,
    STATUS_ABERTO,
    STATUS_CARTAO,
    atualizar_cartao,
    buscar_observador,
    cancelar_cartao,
    concluir_cartao,
    criar_cartao,
    email_cobranca,
    listar_cartoes,
    registrar_cobranca,
    registrar_resposta_setor,
)
from database.master_data import listar_registros, opcoes_referencia
from database.metas_import import executar_target, planejar_target
from database.metas_store import (
    PAPEIS,
    PAPEL_GERENTE,
    adicionar_gestor,
    ajustar_target,
    atualizar_gestor,
    calcular_target,
    definir_meta_mensal,
    listar_gestores,
)


logger = logging.getLogger(__name__)

PAINEL_CARTOES = "Cartões Q-MAX"
_ERROS = (SQLAlchemyError, ValueError, PermissionError)
_MESES = ["Jan", "Fev", "Mar", "Abr", "Mai", "Jun", "Jul", "Ago", "Set", "Out", "Nov", "Dez"]
_ICONES_SITUACAO = {
    "VENCIDA": "🔴 Vencida", "NO PRAZO": "🟢 No prazo", "SEM PRAZO": "⚪ Sem prazo",
    "CONCLUÍDA": "✔ Concluída", "CANCELADA": "✖ Cancelada",
}
_COLUNAS_TABELA = [
    "Nº", "Data", "Situação", "Observador", "Líder", "Turno", "Área observada",
    "Não conformidade", "Ação", "Setor", "Responsável", "Prazo", "Cobranças",
]


def _erro(contexto: str, mensagem: str, erro: Exception) -> None:
    exibir_erro_operacao(logger, contexto, mensagem, erro)


def _motivo_valido(texto: str) -> bool:
    return len((texto or "").strip()) >= TAMANHO_MINIMO_MOTIVO


def filtrar_situacao(tabela: pd.DataFrame, situacao: str) -> pd.DataFrame:
    if situacao == "Todas" or tabela.empty:
        return tabela
    return tabela[tabela["Situação"] == situacao]


def indicadores(tabela: pd.DataFrame) -> dict[str, Any]:
    total = len(tabela)
    concluidos = int((tabela["Status"] == "CONCLUÍDO").sum()) if total else 0
    return {
        "Cartões": total,
        "Abertos": int((tabela["Status"] == STATUS_ABERTO).sum()) if total else 0,
        "Vencidos": int((tabela["Situação"] == "VENCIDA").sum()) if total else 0,
        "Concluídos": concluidos,
        "% concluídos": f"{concluidos / total:.0%}" if total else "—",
    }


# ---------------------------------------------------------------------------
# Operacional
# ---------------------------------------------------------------------------


def _tela_operacional(usuario: Mapping[str, Any]) -> None:
    hoje = date.today()
    try:
        setores = opcoes_referencia("setores", usuario["email"], incluir_inativos=True)
    except _ERROS as erro:
        _erro("Falha ao carregar setores.", "Não foi possível carregar os setores", erro)
        return
    c1, c2, c3, c4, c5 = st.columns([1, 1, 1.2, 1.6, 1.2])
    ano = c1.selectbox("Ano", [hoje.year - offset for offset in range(4)], key="cq_ano")
    mes = c2.selectbox(
        "Mês", [None, *range(1, 13)], index=hoje.month if ano == hoje.year else 0,
        format_func=lambda m: "Todos" if m is None else _MESES[m - 1], key="cq_mes",
    )
    status = c3.selectbox("Status", ["Todos", *STATUS_CARTAO], key="cq_status")
    setor = c4.selectbox(
        "Setor", [None, *setores], format_func=lambda s: "Todos" if s is None else setores[s],
        key="cq_setor",
    )
    situacao = c5.selectbox(
        "Situação", ["Todas", "VENCIDA", "NO PRAZO", "SEM PRAZO", "CONCLUÍDA", "CANCELADA"],
        key="cq_situacao",
    )
    busca = st.text_input(
        "Buscar", placeholder="Observador, líder, área, ação ou responsável", key="cq_busca"
    )
    try:
        tabela = listar_cartoes(
            usuario["email"], ano=ano, mes=mes,
            status=None if status == "Todos" else status, setor_id=setor, busca=busca,
        )
    except _ERROS as erro:
        _erro("Falha ao listar cartões.", "Não foi possível carregar os cartões", erro)
        return
    tabela = filtrar_situacao(tabela, situacao)
    for coluna, (rotulo, valor) in zip(st.columns(5), indicadores(tabela).items()):
        coluna.metric(rotulo, valor)
    if tabela.empty:
        st.info("Nenhum cartão para os filtros selecionados.")
        return
    exibicao = tabela[_COLUNAS_TABELA].copy()
    exibicao["Situação"] = exibicao["Situação"].map(_ICONES_SITUACAO)
    st.dataframe(
        exibicao, hide_index=True, width="stretch",
        column_config={
            "Data": st.column_config.DateColumn(format="DD/MM/YYYY"),
            "Prazo": st.column_config.DateColumn(format="DD/MM/YYYY"),
        },
    )
    st.download_button(
        "⬇️ Exportar (CSV)", tabela.to_csv(index=False, sep=";").encode("utf-8-sig"),
        file_name=f"cartoes_qmax_{ano}_{mes or 'ano'}.csv", mime="text/csv",
        key="cq_exportar",
    )
    if tem_permissao(usuario, PERMISSAO_EDITAR):
        abertos = tabela[tabela["Status"] == STATUS_ABERTO]
        if not abertos.empty:
            _acoes_cartao(usuario, abertos)


def _acoes_cartao(usuario: Mapping[str, Any], abertos: pd.DataFrame) -> None:
    st.markdown("#### Tratar cartão aberto")
    por_numero = {int(l["Nº"]): l for l in abertos.to_dict("records")}
    numero = st.selectbox(
        "Cartão", list(por_numero), key="cq_tratar",
        format_func=lambda n: (
            f"Nº {n} · {por_numero[n]['Setor']} · {por_numero[n]['Área observada'][:50]}"
            f" · {_ICONES_SITUACAO[por_numero[n]['Situação']]}"
        ),
    )
    cartao = por_numero[numero]
    st.caption(f"Ação: {cartao['Ação']}")
    concluir, cobrar, resposta, prazo, cancelar = st.tabs(
        ["✔ Concluir", "✉️ Cobrar setor", "💬 Resposta do setor", "📅 Prazo", "✖ Cancelar"]
    )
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
        st.rerun()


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
            st.rerun()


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
        st.rerun()


# ---------------------------------------------------------------------------
# Metas e Target
# ---------------------------------------------------------------------------


def _farol(atingimento: float) -> str:
    return "🔴" if atingimento < 0.8 else "🟡" if atingimento < 1 else "🟢"


def _tela_metas(usuario: Mapping[str, Any]) -> None:
    hoje = date.today()
    editar = tem_permissao(usuario, PERMISSAO_EDITAR)
    email = usuario["email"]
    c1, c2 = st.columns(2)
    ano = c1.selectbox("Ano", [hoje.year + 1, hoje.year, hoje.year - 1], index=1, key="mt_ano")
    mes = c2.selectbox("Mês", list(range(1, 13)), index=hoje.month - 1,
                       format_func=lambda m: _MESES[m - 1], key="mt_mes")
    try:
        painel = calcular_target(email, ano, mes)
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
    for coluna, (rotulo, valor) in zip(st.columns(4), (
        ("Meta do mês", f"{alvo:,.0f}".replace(",", ".")),
        ("Realizado (gerentes)", realizado),
        ("Atingimento", f"{_farol(atingimento)} {atingimento:.0%}"),
        ("Faltam", max(0, round(alvo - realizado))),
    )):
        coluna.metric(rotulo, valor)
    st.caption(
        "Target = meta × (peso × M.O) ÷ soma do grupo, ou o valor ajustado no mês. "
        "M.O = equipe ativa no RH (afastados fora). Semanas pelos dias úteis."
    )
    if tabela.empty:
        st.info("Nenhum gestor cadastrado na meta.")
    else:
        for papel, aba in zip(PAPEIS, st.tabs(["Gerentes", "Líderes"])):
            with aba:
                grupo = tabela[tabela["Papel"] == papel].copy()
                if grupo.empty:
                    st.info("Nenhum gestor neste grupo.")
                    continue
                grupo["Farol"] = grupo["Atingimento"].map(_farol)
                grupo["Atingimento"] = grupo["Atingimento"].map(lambda v: f"{v:.0%}")
                grupo["Target"] = grupo.apply(
                    lambda l: f"{l['Target']:.1f}" + (" ✎" if l["Ajustado"] else ""), axis=1
                )
                colunas = ["Farol", "Gestor", "Turno", "Peso", "M.O", "Target calculado",
                           "Target", "Realizado", "Pendente", "Atingimento"]
                semanais = [c for c in grupo.columns if c.startswith(("Target S", "Realizado S"))]
                st.dataframe(grupo[colunas + semanais], hide_index=True, width="stretch")
                st.caption("✎ = target ajustado manualmente neste mês.")
    if editar:
        _edicao_metas(usuario, ano, mes, meta, tabela)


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
        st.rerun()


def _edicao_metas(usuario, ano, mes, meta, tabela) -> None:
    email = usuario["email"]
    with st.expander(f"✏️ Meta mensal de {ano}"):
        nova = st.number_input("Meta mensal (cartões/mês)", min_value=1, step=1,
                               value=int(meta or 1), key=f"mt_meta_{ano}")
        motivo = st.text_input("Motivo (obrigatório)", key=f"mt_meta_mot_{ano}")
        if st.button("Salvar meta", key=f"mt_meta_btn_{ano}", disabled=not _motivo_valido(motivo)):
            _executar(lambda: definir_meta_mensal(ano, nova, email, motivo=motivo),
                      "Meta salva.", "Não foi possível salvar a meta")
    if not tabela.empty:
        with st.expander(f"🎯 Ajustar target de {_MESES[mes - 1]}/{ano}"):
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
        with st.expander("📥 Importar gestores e metas da aba Target Gerência (ADMIN)"):
            _importar_target(usuario)
    with st.expander("👥 Gestores da meta"):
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
            por_id = {int(l["id"]): l for l in gestores.to_dict("records")}
            alvo = st.selectbox("Gestor", list(por_id), key="mt_alt_gestor",
                                format_func=lambda i: f"{por_id[i]['Gestor']} ({por_id[i]['Papel']})"
                                + ("" if por_id[i]["Ativo"] else " · fora da meta"))
            c1, c2 = st.columns(2)
            novo_peso = c1.number_input("Novo peso", min_value=0.5, step=0.5,
                                        value=float(por_id[alvo]["Peso"]), key=f"mt_alt_peso_{alvo}")
            motivo = c2.text_input("Motivo (obrigatório)", key=f"mt_alt_mot_{alvo}")
            b1, b2 = st.columns(2)
            if b1.button("Salvar peso", key=f"mt_alt_btn_{alvo}", disabled=not _motivo_valido(motivo)):
                _executar(lambda: atualizar_gestor(alvo, email, motivo=motivo, peso=novo_peso),
                          "Peso alterado.", "Não foi possível alterar")
            ativo = bool(por_id[alvo]["Ativo"])
            if b2.button("Retirar da meta" if ativo else "Recolocar na meta",
                         key=f"mt_alt_sit_{alvo}", disabled=not _motivo_valido(motivo)):
                _executar(lambda: atualizar_gestor(alvo, email, motivo=motivo, ativo=not ativo),
                          "Situação alterada.", "Não foi possível alterar")


# ---------------------------------------------------------------------------
# Tela
# ---------------------------------------------------------------------------


def render_cartoes(usuario: Mapping[str, Any]) -> None:
    if not tem_permissao(usuario, "cartoes.ver"):
        st.error("Seu perfil não tem acesso aos Cartões Q-MAX.")
        return
    mensagem = st.session_state.pop("cq_mensagem", None)
    if mensagem:
        st.success(mensagem)
    abas = ["📋 Operacional", "🎯 Metas e Target"]
    if tem_permissao(usuario, PERMISSAO_EDITAR):
        abas.append("➕ Lançar cartão")
    if tem_permissao(usuario, PERMISSAO_IMPORTAR):
        abas.append("📥 Importar histórico")
    secao = st.radio("Seção", abas, horizontal=True, key="cq_secao",
                     label_visibility="collapsed")
    if secao == "📋 Operacional":
        _tela_operacional(usuario)
    elif secao == "🎯 Metas e Target":
        _tela_metas(usuario)
    elif secao == "➕ Lançar cartão":
        _tela_lancar(usuario)
    else:
        _tela_importar(usuario)


__all__ = ["PAINEL_CARTOES", "filtrar_situacao", "indicadores", "render_cartoes"]
