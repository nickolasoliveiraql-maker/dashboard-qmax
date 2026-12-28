"""Aba "MSA" da Gestão de Calibração: matriz, periodicidade e importação da
planilha "2- SIQ MSA" (ciclo M1) e lançamento de estudo calculado pelo
sistema (ciclo M3, ``core.msa_lancamento``).

As regras e os cálculos dos formulários F01/F04/F05 ficam em
``core.msa_calculo`` e o banco em ``database.msa_store``.
"""

from __future__ import annotations

from datetime import date
import hashlib
import logging
from typing import Any, Callable, Mapping

import pandas as pd
import streamlit as st
from sqlalchemy.exc import SQLAlchemyError

from config.settings import MAX_SPREADSHEET_FILE_MB
from core.auth import TAMANHO_MINIMO_MOTIVO, tem_permissao
from core.msa_calculo import (
    ANOS_MAXIMO,
    APROVADO,
    A_VENCER,
    FORMULARIO_DO_TIPO,
    NO_PRAZO,
    REPROVADO,
    SEM_ESTUDO,
    SITUACAO_REPROVADO,
    SITUACOES,
    TIPOS_ESTUDO,
    VENCIDO,
    resumo_estudo,
)
from core.msa_lancamento import formulario_lancamento, mostrar_resultado
from core.ui_feedback import exibir_erro_operacao
from core.ui_kit import (
    COR_BOM, COR_CRITICO, COR_NEUTRO, COR_OBSERVAR, area_secao, barra_abas, colorir, kpis,
    material, recarregar,
)
from database.calibration_store import exportar_dataframe_excel
from database.engine import url_configurada
from database.msa_store import (
    ORIGEM_EXTERNO,
    ORIGEM_MATRIZ,
    ORIGEM_SISTEMA,
    PERMISSAO_EDITAR,
    PERMISSAO_IMPORTAR,
    anular_estudo,
    atualizar_item,
    carregar_item,
    carregar_matriz,
    carregar_periodicidade,
    criar_item,
    definir_periodicidade,
    importar_matriz,
    lancar_estudo,
    mudar_situacao_item,
    registrar_estudo,
    versao_msa,
)

logger = logging.getLogger(__name__)

ABA_MATRIZ = "📋 Matriz"
ABA_PERIODICIDADE = "📅 Periodicidade"
ABA_IMPORTAR = "📥 Importar"
_ERROS = (SQLAlchemyError, ValueError, PermissionError)
_MENSAGEM = "msa_mensagem"
_COR_SITUACAO = {VENCIDO: COR_CRITICO, SITUACAO_REPROVADO: COR_CRITICO, A_VENCER: COR_OBSERVAR,
                 NO_PRAZO: COR_BOM, SEM_ESTUDO: COR_NEUTRO}
_COR_RESULTADO = {"Aprovado": COR_BOM, "Reprovado": COR_CRITICO, "Anulado": COR_NEUTRO}
_ORIGENS = {ORIGEM_MATRIZ: "Matriz (planilha)", ORIGEM_EXTERNO: "Registrado (Minitab/formulário)",
            ORIGEM_SISTEMA: "Calculado no sistema"}
_RESULTADOS = {APROVADO: "Aprovado", REPROVADO: "Reprovado"}
_COLUNAS_TABELA = ["ASM", "Equipamento", "Descrição", "Estudo", "Sistema de medição",
                   "Último estudo", "Relatório", "Próximo estudo", "Situação", "Na calibração"]


def _erro(mensagem: str, erro: Exception) -> None:
    exibir_erro_operacao(logger, f"MSA: {mensagem}.", mensagem, erro)


def _executar(acao: Callable[[], Any], sucesso: str | Callable[[Any], str], falha: str) -> None:
    try:
        retorno = acao()
    except _ERROS as erro:
        _erro(falha, erro)
    else:
        st.session_state[_MENSAGEM] = sucesso(retorno) if callable(sucesso) else sucesso
        st.session_state["msa_form_n"] = st.session_state.get("msa_form_n", 0) + 1
        recarregar(_matriz_em_cache)


def _motivo_ok(texto: str) -> bool:
    return len((texto or "").strip()) >= TAMANHO_MINIMO_MOTIVO


def _n() -> int:
    return st.session_state.get("msa_form_n", 0)


@st.cache_data(ttl=600, max_entries=8, show_spinner=False)
def _matriz_em_cache(database_url: str, versao: tuple, email: str, hoje: date) -> pd.DataFrame:
    # versao/hoje só entram na chave: mudam a cada gravação e virada de dia.
    return carregar_matriz(email, hoje=hoje)


# ---------------------------------------------------------------------------
# Matriz
# ---------------------------------------------------------------------------


def _kpis(ativos: pd.DataFrame) -> None:
    contagem = ativos["Situação"].value_counts()
    total = len(ativos)
    vencidos = int(contagem.get(VENCIDO, 0))
    reprovados = int(contagem.get(SITUACAO_REPROVADO, 0))
    a_vencer = int(contagem.get(A_VENCER, 0))
    no_prazo = int(contagem.get(NO_PRAZO, 0))
    kpis([
        {"icone": material("straighten"), "rotulo": "Estudos na matriz", "valor": total,
         "contexto": f"{ativos['Equipamento'].replace('', pd.NA).nunique()} equipamento(s)"},
        {"icone": "🟢", "rotulo": "No prazo", "valor": no_prazo,
         "contexto": "aprovados e dentro da periodicidade",
         "progresso": no_prazo / total if total else 0, "tom": "bom"},
        {"icone": "🟡", "rotulo": "A vencer", "valor": a_vencer,
         "contexto": "vencem neste mês", "tom": "atencao" if a_vencer else None},
        {"icone": "🔴", "rotulo": "Vencidos ou reprovados", "valor": vencidos + reprovados,
         "contexto": f"{vencidos} vencido(s), {reprovados} reprovado(s)",
         "tom": "alerta" if vencidos + reprovados else "bom"},
    ])


def _filtrar(matriz: pd.DataFrame) -> pd.DataFrame:
    col_sit, col_tipo, col_busca = st.columns([3, 2, 2])
    situacoes = col_sit.pills("Situação", list(SITUACOES), selection_mode="multi",
                              key="msa_filtro_situacao")
    tipos = col_tipo.multiselect("Estudo", list(TIPOS_ESTUDO), key="msa_filtro_tipo",
                                 placeholder="Todos")
    busca = col_busca.text_input("Buscar", key="msa_filtro_busca",
                                 placeholder="equipamento, área ou relatório")
    filtrado = matriz
    if situacoes:
        filtrado = filtrado[filtrado["Situação"].isin(situacoes)]
    if tipos:
        filtrado = filtrado[filtrado["Estudo"].isin(tipos)]
    if busca.strip():
        texto = busca.strip().upper()
        alvo = (filtrado["Equipamento"] + " " + filtrado["Descrição"] + " "
                + filtrado["Sistema de medição"] + " " + filtrado["Relatório"]).str.upper()
        filtrado = filtrado[alvo.str.contains(texto, regex=False)]
    return filtrado


def _tabela(filtrado: pd.DataFrame) -> pd.DataFrame:
    tabela = filtrado[_COLUNAS_TABELA].copy()
    tabela["Equipamento"] = tabela["Equipamento"].replace("", "—")
    tabela["Na calibração"] = tabela["Na calibração"].map({True: "Sim", False: "Não"})
    return tabela


def _rotulo_item(linha: Mapping[str, Any]) -> str:
    equipamento = linha["Equipamento"] or linha["Descrição"]
    return f"ASM {linha['ASM']} — {linha['Estudo']} — {equipamento} — {linha['Sistema de medição']}"


def _tela_matriz(usuario: Mapping[str, Any]) -> None:
    editar = tem_permissao(usuario, PERMISSAO_EDITAR)
    try:
        matriz = _matriz_em_cache(url_configurada(), versao_msa(), usuario["email"], date.today())
    except _ERROS as erro:
        _erro("Não foi possível carregar a matriz de MSA", erro)
        return
    if matriz.empty:
        st.info("A matriz de MSA está vazia."
                + (" Importe a planilha “2- SIQ MSA” na aba “Importar” ou cadastre um item abaixo."
                   if editar else ""))
        if editar:
            _novo_item(usuario, aberto=True)
        return
    inativos = int((~matriz["Ativo"]).sum())
    mostrar_inativos = inativos and st.toggle(f"Mostrar itens inativos ({inativos})",
                                              key="msa_inativos")
    ativos = matriz[matriz["Ativo"]]
    _kpis(ativos)
    filtrado = _filtrar(matriz if mostrar_inativos else ativos)
    st.caption(f"{len(filtrado)} item(ns) · próximo estudo = último + periodicidade do tipo; "
               "“A vencer” = vence no mês corrente, como na planilha.")
    if filtrado.empty:
        st.info("Nenhum item corresponde aos filtros.")
    else:
        st.dataframe(
            colorir(_tabela(filtrado), {"Situação": _COR_SITUACAO}),
            hide_index=True, width="stretch",
            column_config={
                "ASM": st.column_config.NumberColumn(format="%d", width="small"),
                "Último estudo": st.column_config.DateColumn(format="DD/MM/YYYY"),
                "Próximo estudo": st.column_config.DateColumn(format="DD/MM/YYYY"),
            })
        st.download_button(
            "Exportar matriz para Excel",
            exportar_dataframe_excel(_tabela(filtrado), "MSA", {"Itens": len(filtrado)},
                                     ajustar_largura=True),
            "matriz_msa.xlsx",
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            key="msa_exportar", icon=material("download"))
        opcoes = {int(l["id"]): _rotulo_item(l) for l in filtrado.to_dict("records")}
        escolhido = st.selectbox("Abrir item para ver o histórico de estudos", list(opcoes),
                                 format_func=opcoes.get, key="msa_item", index=None,
                                 placeholder="Escolha um item")
        if escolhido is not None:
            _detalhe(usuario, escolhido, editar)
    if editar:
        _novo_item(usuario, aberto=False)


def _historico(item: Mapping[str, Any]) -> pd.DataFrame:
    linhas = [{
        "Data": e["data_estudo"], "Relatório": e["relatorio"] or "—",
        "Resultado": _RESULTADOS.get(e["resultado"], e["resultado"]) if e["ativo"] else "Anulado",
        "Números": resumo_estudo(item["tipo"], e["numeros"]) or "—",
        "Origem": _ORIGENS.get(e["origem"], e["origem"]), "Registrado por": e["criado_por"],
        "Observação": e["observacao"],
    } for e in item["estudos"]]
    return pd.DataFrame(linhas, columns=["Data", "Relatório", "Resultado", "Números", "Origem",
                                         "Registrado por", "Observação"])


def _calculos_gravados(item: Mapping[str, Any]) -> None:
    calculados = [e for e in item["estudos"] if e["origem"] == ORIGEM_SISTEMA and e["numeros"]]
    if not calculados:
        return
    opcoes = {e["id"]: f"{e['data_estudo']:%d/%m/%Y} — relatório {e['relatorio'] or '—'}"
                       + ("" if e["ativo"] else " (anulado)") for e in calculados}
    escolhido = st.selectbox("Ver o cálculo de um estudo lançado no sistema", list(opcoes),
                             format_func=opcoes.get, index=None, placeholder="Escolha um estudo",
                             key=f"msa_ver_{item['id']}")
    if escolhido is None:
        return
    estudo = next(e for e in calculados if e["id"] == escolhido)
    mostrar_resultado(item["tipo"], estudo["numeros"], estudo["medicoes"],
                      chave=f"msa_ver_{estudo['id']}")
    decisao = estudo["numeros"].get("decisao_qualidade")
    st.caption(f"Gravado como {_RESULTADOS.get(estudo['resultado'], estudo['resultado']).lower()}"
               + (" por decisão da Autoridade da Qualidade" if decisao else "")
               + f" por {estudo['criado_por']}."
               + (f" Justificativa/observação: {estudo['observacao']}"
                  if estudo["observacao"] else ""))


def _detalhe(usuario: Mapping[str, Any], item_id: int, editar: bool) -> None:
    try:
        item = carregar_item(item_id, usuario["email"])
    except _ERROS as erro:
        _erro("Não foi possível abrir o item", erro)
        return
    formulario = FORMULARIO_DO_TIPO.get(item["tipo"], "")
    st.markdown(f"**ASM {item['asm']}** · {item['tipo']} (formulário EAGP_4-3_CS_07-{formulario})"
                f" · {item['equipamento'] or 'sem nº de equipamento'} · {item['descricao']} · "
                f"{item['sistema']}" + ("" if item["ativo"] else " · **inativo**"))
    if item["observacao"]:
        st.caption(item["observacao"])
    historico = _historico(item)
    if historico.empty:
        st.info("Nenhum estudo registrado para este item.")
    else:
        st.dataframe(colorir(historico, {"Resultado": _COR_RESULTADO}), hide_index=True,
                     width="stretch",
                     column_config={"Data": st.column_config.DateColumn(format="DD/MM/YYYY")})
        _calculos_gravados(item)
    if editar:
        _gestao_item(usuario, item)


def _registrar(usuario: Mapping[str, Any], item: Mapping[str, Any], chave: str) -> None:
    with st.expander("Registrar estudo feito fora do sistema", icon=material("edit_note")):
        st.caption("Para estudos já feitos no Minitab ou nos formulários Excel: só data, "
                   "relatório e resultado, sem as medições.")
        col_data, col_rel, col_res = st.columns(3)
        quando = col_data.date_input("Data do estudo", value=None, max_value=date.today(),
                                     format="DD/MM/YYYY", key=f"msa_reg_data_{chave}")
        relatorio = col_rel.text_input("Nº do relatório", key=f"msa_reg_rel_{chave}",
                                       max_chars=40)
        resultado = col_res.segmented_control("Resultado", list(_RESULTADOS),
                                              format_func=_RESULTADOS.get,
                                              key=f"msa_reg_res_{chave}")
        observacao = st.text_area("Observação (opcional)", key=f"msa_reg_obs_{chave}",
                                  max_chars=2000, height=68)
        if st.button("Registrar estudo", type="primary", key=f"msa_reg_btn_{chave}",
                     disabled=quando is None or not relatorio.strip() or resultado is None):
            _executar(lambda: registrar_estudo(item["id"], {
                "data": quando, "relatorio": relatorio, "resultado": resultado,
                "observacao": observacao}, usuario["email"]),
                f"Estudo do ASM {item['asm']} registrado.", "Não foi possível registrar o estudo")


def _anular(usuario: Mapping[str, Any], item: Mapping[str, Any], chave: str) -> None:
    ativos = [e for e in item["estudos"] if e["ativo"]]
    if not ativos:
        return
    with st.expander("Anular estudo lançado errado", icon=material("block")):
        opcoes = {e["id"]: f"{e['data_estudo']:%d/%m/%Y} — relatório {e['relatorio'] or '—'} — "
                           f"{_RESULTADOS.get(e['resultado'], e['resultado']).lower()}"
                  for e in ativos}
        estudo = st.selectbox("Estudo", list(opcoes), format_func=opcoes.get,
                              key=f"msa_anu_est_{chave}")
        motivo = st.text_input("Motivo (obrigatório)", key=f"msa_anu_mot_{chave}")
        if st.button("Anular estudo", key=f"msa_anu_btn_{chave}", disabled=not _motivo_ok(motivo)):
            _executar(lambda: anular_estudo(estudo, usuario["email"], motivo=motivo),
                      "Estudo anulado; o vencimento passa a contar do estudo anterior.",
                      "Não foi possível anular o estudo")


def _campos_item(chave: str, base: Mapping[str, Any] | None) -> dict[str, Any]:
    base = base or {}
    col_tipo, col_eq, col_desc = st.columns(3)
    tipos = list(TIPOS_ESTUDO)
    tipo = col_tipo.selectbox("Estudo", tipos, key=f"{chave}_tipo",
                              index=tipos.index(base["tipo"]) if base.get("tipo") in tipos else 0)
    equipamento = col_eq.text_input("Nº do equipamento", value=base.get("equipamento", ""),
                                    key=f"{chave}_eq", max_chars=120,
                                    help="Deixe vazio para inspeção visual.")
    descricao = col_desc.text_input("Descrição do equipamento", value=base.get("descricao", ""),
                                    key=f"{chave}_desc", max_chars=120,
                                    placeholder="MICRÔMETRO, VISUAL…")
    sistema = st.text_input("Sistema de medição (área ou processo)", value=base.get("sistema", ""),
                            key=f"{chave}_sis", max_chars=200, placeholder="BODY - GM")
    observacao = st.text_area("Observação (opcional)", value=base.get("observacao", ""),
                              key=f"{chave}_obs", max_chars=2000, height=68)
    return {"tipo": tipo, "equipamento": equipamento, "descricao": descricao,
            "sistema": sistema, "observacao": observacao}


def _gestao_item(usuario: Mapping[str, Any], item: Mapping[str, Any]) -> None:
    chave = f"{item['id']}_{_n()}"
    if item["ativo"]:
        formulario_lancamento(item, chave, lambda dados: _executar(
            lambda: lancar_estudo(item["id"], dados, usuario["email"]),
            lambda r: f"Estudo do ASM {item['asm']} gravado: {r['resultado'].lower()}"
                      + (f" ({r['resumo']})." if r["resumo"] else "."),
            "Não foi possível gravar o estudo"))
        _registrar(usuario, item, chave)
        _anular(usuario, item, chave)
        with st.expander("Corrigir item", icon=material("edit")):
            dados = _campos_item(f"msa_ed_{chave}", item)
            motivo = st.text_input("Motivo da correção (obrigatório)", key=f"msa_ed_mot_{chave}")
            if st.button("Salvar correção", key=f"msa_ed_btn_{chave}",
                         disabled=not _motivo_ok(motivo)):
                _executar(lambda: atualizar_item(item["id"], dados, usuario["email"],
                                                 motivo=motivo),
                          lambda n: f"Item corrigido ({n} campo(s))." if n else
                          "Nada mudou no item.", "Não foi possível corrigir o item")
    rotulo = "Inativar item" if item["ativo"] else "Reativar item"
    with st.expander(rotulo, icon=material("pause" if item["ativo"] else "play_arrow")):
        if item["ativo"]:
            st.caption("O item sai da matriz e dos vencimentos; o histórico fica guardado.")
        motivo = st.text_input("Motivo (obrigatório)", key=f"msa_sit_mot_{chave}")
        if st.button(rotulo, key=f"msa_sit_btn_{chave}", disabled=not _motivo_ok(motivo)):
            _executar(lambda: mudar_situacao_item(item["id"], not item["ativo"],
                                                  usuario["email"], motivo=motivo),
                      f"ASM {item['asm']} " + ("inativado." if item["ativo"] else "reativado."),
                      "Não foi possível mudar a situação do item")


def _novo_item(usuario: Mapping[str, Any], aberto: bool) -> None:
    with st.expander("Novo item na matriz", expanded=aberto, icon=material("add_circle")):
        dados = _campos_item(f"msa_novo_{_n()}", None)
        if st.button("Cadastrar item", type="primary", key="msa_novo_btn",
                     disabled=len(dados["descricao"].strip()) < 2
                     or len(dados["sistema"].strip()) < 2):
            _executar(lambda: criar_item(dados, usuario["email"]),
                      lambda asm: f"Item ASM {asm} cadastrado. Registre o estudo ao abri-lo.",
                      "Não foi possível cadastrar o item")


# ---------------------------------------------------------------------------
# Periodicidade e importação
# ---------------------------------------------------------------------------


def _tela_periodicidade(usuario: Mapping[str, Any]) -> None:
    try:
        anos = carregar_periodicidade(usuario["email"])
    except _ERROS as erro:
        _erro("Não foi possível carregar a periodicidade", erro)
        return
    st.caption("Frequência dos estudos quando o cliente não especifica outra (nota 1 da "
               "matriz). O próximo estudo soma 365 dias por ano, como a planilha.")
    st.dataframe(pd.DataFrame({"Estudo": list(anos), "Periodicidade (anos)": list(anos.values()),
                               "Dias somados": [365 * a for a in anos.values()]}),
                 hide_index=True, width="stretch")
    if not tem_permissao(usuario, PERMISSAO_EDITAR):
        return
    with st.expander("Mudar periodicidade", icon=material("edit")):
        chave = _n()
        col_tipo, col_anos = st.columns(2)
        tipo = col_tipo.selectbox("Estudo", list(anos), key=f"msa_per_tipo_{chave}")
        novo = col_anos.number_input("Anos", min_value=1, max_value=ANOS_MAXIMO, step=1,
                                     value=anos[tipo], key=f"msa_per_anos_{chave}_{tipo}")
        motivo = st.text_input("Motivo (obrigatório)", key=f"msa_per_mot_{chave}")
        if st.button("Salvar periodicidade", key=f"msa_per_btn_{chave}",
                     disabled=int(novo) == anos[tipo] or not _motivo_ok(motivo)):
            _executar(lambda: definir_periodicidade(tipo, int(novo), usuario["email"],
                                                    motivo=motivo),
                      f"Periodicidade de {tipo} alterada para {int(novo)} ano(s).",
                      "Não foi possível mudar a periodicidade")


def _tela_importacao(usuario: Mapping[str, Any]) -> None:
    arquivo = st.file_uploader("Planilha da matriz de MSA (2- SIQ MSA .xlsm)",
                               type=["xlsm", "xlsx"], max_upload_size=MAX_SPREADSHEET_FILE_MB,
                               key="msa_arquivo")
    st.caption("O nº ASM liga cada linha ao item: linhas novas são cadastradas; nas que já "
               "existem, o que mudou é corrigido e um estudo com data nova entra no histórico. "
               "Próximo estudo e status são recalculados; a coluna oculta VERIFICAÇÃO ANUAL "
               "não é importada.")
    if arquivo is None:
        return
    conteudo = arquivo.getvalue()
    chave = f"{arquivo.name}:{hashlib.sha256(conteudo).hexdigest()}"
    if st.session_state.get("_msa_importacao") != chave:
        try:
            resultado = importar_matriz(conteudo, arquivo.name, usuario["email"])
        except _ERROS as erro:
            _erro("Não foi possível importar a matriz", erro)
            return
        st.session_state["_msa_importacao"] = chave
        st.session_state["_msa_importacao_resultado"] = resultado
        _matriz_em_cache.clear()
    resultado = st.session_state.get("_msa_importacao_resultado") or {}
    st.success(f"Importação concluída: {resultado.get('novos', 0)} item(ns) novo(s), "
               f"{resultado.get('atualizados', 0)} atualizado(s), "
               f"{resultado.get('inalterados', 0)} sem alteração; "
               f"{resultado.get('estudos', 0)} estudo(s) gravado(s).")


def tela_msa(usuario: Mapping[str, Any]) -> None:
    mensagem = st.session_state.pop(_MENSAGEM, None)
    if mensagem:
        st.success(mensagem, icon=":material/check_circle:")
    abas = [ABA_MATRIZ, ABA_PERIODICIDADE]
    if tem_permissao(usuario, PERMISSAO_IMPORTAR):
        abas.append(ABA_IMPORTAR)
    aba = barra_abas(abas, "cal_msa", gestao=(ABA_IMPORTAR,))
    with area_secao("cal_msa", aba):
        if aba == ABA_IMPORTAR:
            _tela_importacao(usuario)
        elif aba == ABA_PERIODICIDADE:
            _tela_periodicidade(usuario)
        else:
            _tela_matriz(usuario)


__all__ = ["ABA_IMPORTAR", "ABA_MATRIZ", "ABA_PERIODICIDADE", "tela_msa"]
