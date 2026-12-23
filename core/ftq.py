"""Telas do FTQ — painel de engenharia, saneamento e importação."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from html import escape
import logging
from typing import Any, Mapping

import pandas as pd
import streamlit as st
from sqlalchemy.exc import SQLAlchemyError

from core.arranque import tela_curva_arranque
from core.auth import tem_permissao
from core.ftq_analise import (
    CLASSE_INCONCLUSIVO,
    CLASSE_PROCESSO,
    CLASSE_TREINAMENTO,
    indicadores,
    pareto,
    pares_invertidos,
    processo_operador,
    ranking_pontos,
    surtos,
    tempo_deteccao,
    tendencia_diaria,
)
from core.ftq_visual import (
    CONFIG,
    cartoes_html,
    figura_barras,
    figura_calor,
    figura_diaria,
    figura_lollipop,
    figura_pareto,
    numero_br,
)
from core.ui_feedback import confirmar_acao_sensivel, exibir_erro_operacao
from core.ui_kit import (
    COR_ATENCAO,
    COR_BOM,
    COR_CRITICO,
    COR_INFO,
    COR_NEUTRO,
    COR_OBSERVAR,
    area_secao,
    barra_abas,
    colorir,
    icone_html,
    material,
    recarregar,
)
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
from database.ftq_contencao_store import (
    ABERTA,
    CANCELADA,
    CONCLUIDA,
    VENCIDA,
    cancelar_contencao,
    chave_surto,
    concluir_contencao,
    contencao_por_surto,
    criar_contencao,
    listar_contencoes,
)
from database.ftq_contencao_store import PERMISSAO_EDITAR as PERMISSAO_CONTENCAO
from database.engine import url_configurada
from database.master_data import CATEGORIAS_6M, CRITICIDADES_DEFEITO, opcoes_referencia


logger = logging.getLogger(__name__)
PAINEL_FTQ = "FTQ"
_ERROS = (SQLAlchemyError, ValueError, PermissionError)


def _erro(contexto: str, mensagem: str, erro: Exception) -> None:
    exibir_erro_operacao(logger, contexto, mensagem, erro)


@st.cache_data(ttl=300, max_entries=20, show_spinner=False)
def _registros_em_cache(database_url: str, email: str, inicio: datetime,
                        fim: datetime) -> pd.DataFrame:
    """Registros em memória por banco + usuário + período: trocar de aba ou de
    filtro não volta ao banco. Limpo ao importar ou sanear. A chave inclui o
    usuário, então a regra LGPD (coluna de operador) continua por perfil."""
    return carregar_registros(email, database_url, inicio=inicio, fim=fim)


def _recarregar(invalidar: bool = False) -> None:
    """Roda de novo só o FTQ; ``invalidar`` descarta os registros em cache."""
    recarregar(*((_registros_em_cache,) if invalidar else ()))


# ---------------------------------------------------------------------------
# Foco (drill-down): clicar numa barra filtra todas as abas
# ---------------------------------------------------------------------------

_CAMPOS_FOCO = {"produto": "Produto", "posto": "Posto", "conector": "Conector",
                "defeito": "Defeito"}


def _grafico(figura, nome: str, campo: str | None = None, eixo: str = "y") -> None:
    """Desenha a figura; com ``campo``, um clique na barra vira foco."""
    if campo is None:
        st.plotly_chart(figura, width="stretch", config=CONFIG, key=f"ftq_g_{nome}")
        return
    versao = st.session_state.get("ftq_foco_versao", 0)
    evento = st.plotly_chart(figura, width="stretch", config=CONFIG, on_select="rerun",
                             selection_mode="points", key=f"ftq_g_{nome}_{versao}")
    try:
        pontos = evento["selection"]["points"]
    except (KeyError, TypeError):
        pontos = []
    valor = next((p.get(eixo) for p in pontos if p.get(eixo) not in (None, "")), None)
    if valor is not None:
        st.session_state["ftq_foco"] = (campo, str(valor))
        st.session_state["ftq_foco_versao"] = versao + 1
        _recarregar()


def _aplicar_foco(dados: pd.DataFrame) -> pd.DataFrame:
    foco = st.session_state.get("ftq_foco")
    if not foco or foco[0] not in dados.columns:
        return dados
    campo, valor = foco
    esquerda, direita = st.columns([5, 1], vertical_alignment="center")
    esquerda.markdown(
        f"<span class='qmax-foco'>{icone_html('filter_center_focus')} "
        f"Focado em {_CAMPOS_FOCO[campo]}: "
        f"<b>{escape(valor)}</b> — vale para todas as abas</span>",
        unsafe_allow_html=True,
    )
    if direita.button("Limpar foco", key="ftq_foco_limpar", width="stretch",
                      icon=material("close")):
        st.session_state.pop("ftq_foco", None)
        st.session_state["ftq_foco_versao"] = st.session_state.get("ftq_foco_versao", 0) + 1
        _recarregar()
    return dados[dados[campo].astype(str) == valor]


# ---------------------------------------------------------------------------
# Filtros, KPIs e painéis
# ---------------------------------------------------------------------------


def _kpis(dados: pd.DataFrame) -> None:
    valores = indicadores(dados)
    dias = max(1, (dados["data_deteccao"].max() - dados["data_deteccao"].min()).days + 1)
    completos = int((dados["status_saneamento"] == "COMPLETO").sum())
    tempos = dados["tempo_deteccao_minutos"].dropna() / 60
    p90 = f"P90 {numero_br(tempos.quantile(0.9))} h · " if not tempos.empty else ""
    st.markdown(cartoes_html([
        {"icone": material("bug_report"), "rotulo": "Defeitos", "valor": valores["Defeitos"],
         "contexto": f"{numero_br(len(dados) / dias)} por dia em {dias} dia(s)",
         "dica": "Sem a quantidade produzida não há FTQ % / PPM: os indicadores são contagens."},
        {"icone": material("cable"), "rotulo": "Chicotes com defeito", "valor": valores["Chicotes com defeito"],
         "contexto": "JITs distintos no período"},
        {"icone": material("repeat"), "rotulo": "Defeitos por chicote", "valor": valores["Defeitos por chicote"],
         "contexto": "acima de 1 = chicote com mais de um erro"},
        {"icone": material("cleaning_services"), "rotulo": "Saneados", "valor": valores["Saneados"],
         "contexto": f"{len(dados) - completos} registro(s) com pendência",
         "progresso": completos / len(dados) if len(dados) else 0},
        {"icone": material("timer"), "rotulo": "Mediana até detecção", "valor": valores["Mediana até detecção"],
         "contexto": f"{p90}{len(tempos) / len(dados):.0%} com horário de montagem"
         if len(dados) else ""},
    ]), unsafe_allow_html=True)


def _filtrar(usuario: Mapping[str, Any]) -> pd.DataFrame | None:
    hoje = date.today()
    c1, c2, c3, c4 = st.columns([1.3, 2, 1, 1])
    periodo = c1.date_input(
        "Período", help="Data do lançamento no FTQ (detecção).",
        value=(hoje.replace(day=1) - timedelta(days=45), hoje),
        format="DD/MM/YYYY", key="ftq_periodo",
    )
    if not isinstance(periodo, tuple) or len(periodo) != 2:
        st.info("Escolha a data inicial e a final.")
        return None
    inicio, fim = periodo
    try:
        dados = _registros_em_cache(
            url_configurada(), usuario["email"],
            datetime.combine(inicio, datetime.min.time()),
            datetime.combine(fim + timedelta(days=1), datetime.min.time()),
        )
    except _ERROS as erro:
        _erro("Falha ao carregar FTQ.", "Não foi possível carregar os registros de FTQ", erro)
        return None
    if dados.empty:
        st.info("Nenhum registro de FTQ no período. Importe a exportação do sistema de teste.")
        return None
    produtos = c2.multiselect("Produto / linha", sorted(dados["produto"].unique()),
                              key="ftq_produtos", placeholder="Todos os produtos")
    turno = c3.selectbox("Turno", ["Todos", *sorted(dados["turno"].unique())], key="ftq_turno")
    local = c4.selectbox("Local de detecção", ["Todos", *sorted(dados["local_deteccao"].unique())],
                         key="ftq_local")
    if produtos:
        dados = dados[dados["produto"].isin(produtos)]
    if turno != "Todos":
        dados = dados[dados["turno"] == turno]
    if local != "Todos":
        dados = dados[dados["local_deteccao"] == local]
    dados = _aplicar_foco(dados)
    if dados.empty:
        st.info("Nenhum registro com esses filtros.")
        return None
    _kpis(dados)
    return dados


def _barra_progresso(maximo: int, rotulo: str = "Defeitos", ajuda: str | None = None):
    return st.column_config.ProgressColumn(rotulo, format="%d", min_value=0,
                                           max_value=max(int(maximo), 1), help=ajuda)


def _painel(dados: pd.DataFrame) -> None:
    total = len(dados)
    _grafico(figura_diaria(tendencia_diaria(dados)), "diario")
    st.caption(f"{material('lightbulb')} Clique numa barra de defeito, produto, posto ou conector para focar "
               "nela em todas as abas.")
    _grafico(figura_pareto(pareto(dados, "defeito", top=8), "defeito", total,
                           "Pareto de defeitos (top 8)"), "pareto", "defeito", eixo="x")
    esquerda, direita = st.columns(2)
    with esquerda:
        _grafico(figura_barras(pareto(dados, "produto"), "produto", total,
                               "Por produto / linha"), "produto", "produto")
        _grafico(figura_barras(pareto(dados, "posto"), "posto", total,
                               "Postos com mais defeitos"), "posto", "posto")
    with direita:
        _grafico(figura_barras(pareto(dados, "conector"), "conector", total,
                               "Conectores com mais defeitos"), "conector", "conector")
        st.markdown("##### TOP 3 por produto")
        for produto in pareto(dados, "produto", top=3)["produto"]:
            grupo = dados[dados["produto"] == produto]
            with st.expander(f"{produto} — {len(grupo)} defeito(s)"):
                for campo, titulo in (("defeito", "Defeito"), ("posto", "Posto"),
                                      ("conector", "Conector")):
                    tabela = pareto(grupo, campo, top=3).rename(columns={campo: titulo})
                    st.dataframe(
                        tabela, hide_index=True, width="stretch",
                        column_config={
                            "Defeitos": _barra_progresso(len(grupo)),
                            "% acumulado": st.column_config.NumberColumn(format="%.1f%%"),
                        },
                    )


def _engenharia(dados: pd.DataFrame) -> None:
    st.markdown("##### Pontos do chicote com mais defeitos (conector × cavidade × circuito)")
    ranking = ranking_pontos(dados)
    st.dataframe(ranking, hide_index=True, width="stretch",
                 column_config={"Defeitos": _barra_progresso(
                     ranking["Defeitos"].max() if not ranking.empty else 1)})
    st.markdown("##### Inversões recorrentes — candidatas a poka-yoke")
    minimo = st.slider("Repetições mínimas do mesmo par", 2, 10, 2, key="ftq_inv_min")
    pares = pares_invertidos(dados, minimo)
    if pares.empty:
        st.info("Nenhum par de circuitos invertido se repetiu no período.")
    else:
        st.dataframe(pares, hide_index=True, width="stretch",
                     column_config={"Inversões": _barra_progresso(pares["Inversões"].max(),
                                                                  "Inversões")})
        st.caption("Mesmo par trocado várias vezes, em postos ou operadores diferentes, "
                   "indica causa de produto/processo (ex.: conectores iguais, cores próximas).")


_SURTO_CRITICO = 8


def _nivel_surto(ocorrencias: int) -> str:
    if ocorrencias >= _SURTO_CRITICO:
        return "Crítico"
    return "Atenção" if ocorrencias >= 3 else "Observar"


_COR_NIVEL = {"Crítico": COR_CRITICO, "Atenção": COR_ATENCAO, "Observar": COR_OBSERVAR}
_COR_MARKDOWN = {"Crítico": "red", "Atenção": "orange", "Observar": "yellow"}
_ROTULO_CONTENCAO = {ABERTA: "aberta", VENCIDA: "vencida", CONCLUIDA: "concluída",
                     CANCELADA: "cancelada"}
_COR_CONTENCAO = {"aberta": COR_BOM, "vencida": COR_CRITICO, "concluída": COR_INFO,
                  "cancelada": COR_NEUTRO}


def _cor_contencao(texto: Any) -> str | None:
    return _COR_CONTENCAO.get(str(texto).rsplit(" ", 1)[-1])


def _surto_da_linha(linha: Mapping[str, Any]) -> dict[str, Any]:
    return {"dia": linha["Dia"], "turno": linha["Turno"], "produto": linha["Produto"],
            "posto": linha["Posto"], "conector": linha["Conector"],
            "defeito": linha["Defeito"], "ocorrencias": int(linha["Ocorrências"]),
            "janela": f"{linha['Primeira']:%H:%M}–{linha['Última']:%H:%M}"}


def _rotulo_contencao(contencao: Mapping[str, Any] | None) -> str:
    if contencao is None:
        return "—"
    return f"CT-{contencao['id']} {_ROTULO_CONTENCAO[contencao['situacao']]}"


def _form_contencao(surto: Mapping[str, Any], usuario: Mapping[str, Any]) -> None:
    with st.form("ftq_contencao_form", border=False):
        acao = st.text_area("Ação de contenção imediata", key="ftq_ct_acao",
                            placeholder="Ex.: segregar e retestar os chicotes do turno; "
                                        "reforçar a instrução no posto.")
        c1, c2 = st.columns([2, 1])
        responsavel = c1.text_input("Responsável", key="ftq_ct_resp")
        prazo = c2.date_input("Prazo", value=date.today() + timedelta(days=1),
                              min_value=date.today(), format="DD/MM/YYYY", key="ftq_ct_prazo")
        if not st.form_submit_button("Gerar ação de contenção", type="primary",
                                     icon=material("bolt")):
            return
    try:
        numero = criar_contencao(surto, {"acao": acao, "responsavel": responsavel,
                                         "prazo": prazo}, usuario["email"])
    except _ERROS as erro:
        _erro("Falha ao abrir contenção.", "Não foi possível abrir a contenção", erro)
        return
    st.session_state["ftq_mensagem"] = f"Contenção CT-{numero} aberta."
    _recarregar()


def _detalhe_contencao(contencao: Mapping[str, Any]) -> None:
    st.markdown(
        f"**CT-{contencao['id']} · {_ROTULO_CONTENCAO[contencao['situacao']]}** — "
        f"{contencao['acao']}  \nResponsável: {contencao['responsavel']} · "
        f"prazo {contencao['prazo']:%d/%m/%Y}"
        + (f" · concluída em {contencao['concluido_em']:%d/%m/%Y}: {contencao['evidencia']}"
           if contencao["status"] == CONCLUIDA else "")
    )


def _encerrar_contencoes(tabela: pd.DataFrame, usuario: Mapping[str, Any]) -> None:
    abertas = tabela[tabela["status"] == ABERTA]
    vencidas = int((abertas["situacao"] == VENCIDA).sum())
    titulo = f"Contenções do FTQ — {len(abertas)} aberta(s)" + (
        f", {vencidas} vencida(s)" if vencidas else "")
    with st.expander(titulo, expanded=bool(vencidas), icon=material("assignment")):
        if tabela.empty:
            st.caption("Nenhuma contenção aberta até agora. Selecione um surto para abrir.")
            return
        so_abertas = st.toggle("Só abertas", value=True, key="ftq_ct_so_abertas")
        vista = abertas if so_abertas else tabela
        lista = pd.DataFrame({
            "Nº": "CT-" + vista["id"].astype(str),
            "Situação": vista["situacao"].map(_ROTULO_CONTENCAO),
            "Surto": pd.to_datetime(vista["dia"]).dt.strftime("%d/%m") + " · " + vista["turno"]
            + " · " + vista["produto"] + " · posto " + vista["posto"],
            "Defeito": vista["defeito"], "Ação": vista["acao"],
            "Responsável": vista["responsavel"],
            "Prazo": pd.to_datetime(vista["prazo"]).dt.strftime("%d/%m/%Y"),
        })
        st.dataframe(colorir(lista, {"Situação": _cor_contencao}), hide_index=True,
                     width="stretch")
        if abertas.empty or not tem_permissao(usuario, PERMISSAO_CONTENCAO):
            return
        opcoes = {f"CT-{l['id']} — {l['produto']} · posto {l['posto']} · {l['defeito']}": l["id"]
                  for l in abertas.to_dict("records")}
        escolha = st.selectbox("Encerrar a contenção", list(opcoes), key="ftq_ct_escolha")
        texto = st.text_input("Evidência (para concluir) ou motivo (para cancelar)",
                              key="ftq_ct_texto")
        c1, c2, _ = st.columns([1, 1, 3])
        concluir = c1.button("Concluir", key="ftq_ct_concluir", width="stretch",
                             icon=material("check_circle"))
        cancelar = c2.button("Cancelar", key="ftq_ct_cancelar", width="stretch",
                             icon=material("cancel"))
        if not (concluir or cancelar):
            return
        try:
            if concluir:
                concluir_contencao(opcoes[escolha], texto, usuario["email"])
            else:
                cancelar_contencao(opcoes[escolha], texto, usuario["email"])
        except _ERROS as erro:
            _erro("Falha ao encerrar contenção.", "Não foi possível encerrar a contenção", erro)
            return
        st.session_state["ftq_mensagem"] = (f"Contenção CT-{opcoes[escolha]} "
                                            + ("concluída." if concluir else "cancelada."))
        _recarregar()


def _radar(dados: pd.DataFrame, usuario: Mapping[str, Any]) -> None:
    limite = st.slider("Ocorrências no mesmo dia e turno", 2, 10, 3, key="ftq_surto_lim")
    try:
        registradas = listar_contencoes(usuario["email"])
    except _ERROS as erro:
        _erro("Falha ao carregar contenções.", "Não foi possível carregar as contenções", erro)
        return
    _encerrar_contencoes(registradas, usuario)
    tabela = surtos(dados, limite)
    if tabela.empty:
        st.success("Nenhum surto no período com esse limite.", icon=material("check_circle"))
        return
    por_surto = contencao_por_surto(registradas)
    tabela = tabela.reset_index(drop=True)
    contencao_da_linha = [por_surto.get(chave_surto(_surto_da_linha(l)))
                          for l in tabela.to_dict("records")]
    criticos = int((tabela["Ocorrências"] >= _SURTO_CRITICO).sum())
    esquerda, direita = st.columns(2)
    esquerda.markdown(
        f"<div class='qmax-nivel critico'>{icone_html('error')} <b>{criticos}</b>crítico(s) — "
        f"{_SURTO_CRITICO} ou mais no mesmo dia/turno</div>", unsafe_allow_html=True)
    direita.markdown(
        f"<div class='qmax-nivel atencao'>{icone_html('warning')} "
        f"<b>{len(tabela) - criticos}</b>em atenção — "
        f"de {limite} a {_SURTO_CRITICO - 1}</div>", unsafe_allow_html=True)
    vista = tabela.assign(
        Nível=tabela["Ocorrências"].map(_nivel_surto),
        Dia=pd.to_datetime(tabela["Dia"]).dt.strftime("%d/%m"),
        Janela=tabela["Primeira"].dt.strftime("%H:%M") + "–" + tabela["Última"].dt.strftime("%H:%M"),
        Contenção=[_rotulo_contencao(c) for c in contencao_da_linha],
    )[["Nível", "Contenção", "Dia", "Turno", "Produto", "Posto", "Conector", "Defeito",
       "Ocorrências", "Janela"]]
    st.caption("Selecione uma linha para abrir ou ver a ação de contenção.")
    evento = st.dataframe(
        colorir(vista, {"Nível": _COR_NIVEL, "Contenção": _cor_contencao}),
        hide_index=True, width="stretch", on_select="rerun",
        selection_mode="single-row", key="ftq_surtos_tabela",
        column_config={"Ocorrências": _barra_progresso(vista["Ocorrências"].max(),
                                                       "Ocorrências"),
                       "Janela": st.column_config.TextColumn(help="Primeira–última detecção")},
    )
    linhas = evento["selection"]["rows"] if evento else []
    if linhas:
        surto = vista.iloc[linhas[0]]
        with st.container(border=True):
            st.markdown(
                f"**:{_COR_MARKDOWN[surto['Nível']]}[{surto['Nível']}] · "
                f"{surto['Produto']} · posto {surto['Posto']} · "
                f"conector {surto['Conector']}**  \n{surto['Defeito']} — "
                f"{surto['Ocorrências']} ocorrência(s) em {surto['Dia']} ({surto['Turno']}, "
                f"{surto['Janela']})"
            )
            contencao = contencao_da_linha[linhas[0]]
            if contencao is not None:
                _detalhe_contencao(contencao)
            elif tem_permissao(usuario, PERMISSAO_CONTENCAO):
                _form_contencao(_surto_da_linha(tabela.iloc[linhas[0]]), usuario)
            else:
                st.caption("Sem contenção aberta. Só ADMIN e QUALIDADE abrem contenções.")


_HIPOTESES = {
    CLASSE_PROCESSO: "Processo / instrução",
    CLASSE_TREINAMENTO: "Treinamento individual",
    CLASSE_INCONCLUSIVO: "Inconclusivo",
}
_COR_HIPOTESE = {"Processo / instrução": COR_INFO, "Treinamento individual": COR_ATENCAO,
                 "Inconclusivo": COR_NEUTRO}


def _processo_operador(dados: pd.DataFrame) -> None:
    st.caption(
        "Hipótese, não julgamento: vários operadores errando o mesmo ponto sugere "
        "problema de posto/instrução; um operador concentrando o erro sugere "
        "treinamento. Sem a produção por pessoa há viés de exposição. Nomes visíveis "
        "só para ADMIN/QUALIDADE (LGPD)."
    )
    c1, c2 = st.columns([1, 2])
    minimo = c1.slider("Erros mínimos no posto + conector", 3, 20, 5, key="ftq_po_min")
    tabela = processo_operador(dados, minimo)
    if tabela.empty:
        st.info("Nenhum posto + conector com erros suficientes para concluir.")
        return
    tabela = tabela.assign(
        Hipótese=tabela["Hipótese"].map(_HIPOTESES).fillna(tabela["Hipótese"]),
        **{"Maior concentração": tabela["Maior concentração"].str.rstrip("%").astype(int)},
    )
    contagem = tabela["Hipótese"].value_counts()
    opcoes = [h for h in _HIPOTESES.values() if h in contagem]
    escolha = c2.pills("Tipo de hipótese", opcoes, selection_mode="multi", default=opcoes,
                       key="ftq_po_hipoteses",
                       format_func=lambda h: f"{h} ({contagem.get(h, 0)})")
    tabela = tabela[tabela["Hipótese"].isin(escolha or [])]
    if tabela.empty:
        st.info("Nenhuma linha com os tipos de hipótese escolhidos.")
        return
    st.dataframe(
        colorir(tabela, {"Hipótese": _COR_HIPOTESE}), hide_index=True, width="stretch",
        column_config={
            "Erros": _barra_progresso(tabela["Erros"].max(), "Erros"),
            "Maior concentração": st.column_config.ProgressColumn(
                "Maior concentração", format="%d%%", min_value=0, max_value=100,
                help="Parcela dos erros do posto + conector feita pelo operador mais frequente."),
        },
    )


def _tempo(dados: pd.DataFrame) -> None:
    tabela = tempo_deteccao(dados)
    st.caption("Tempo entre a montagem (OCORRIDO) e a captura no teste (LANÇAMENTO FTQ). "
               "Mediana e P90 resistem a extremos; registros sem OCORRIDO ou com tempo "
               "negativo ficam de fora.")
    if tabela["Mediana (h)"].notna().any():
        _grafico(figura_lollipop(tabela), "lollipop")
    else:
        st.info("Nenhum registro com horário de montagem (OCORRIDO) no período.")
    base = st.radio("Mapa de calor pelo horário de", ["Montagem (OCORRIDO)",
                                                       "Detecção (LANÇAMENTO FTQ)"],
                    horizontal=True, key="ftq_calor_base")
    coluna = "data_ocorrencia" if base.startswith("Montagem") else "data_deteccao"
    momentos = dados[coluna] if coluna in dados.columns else pd.Series(dtype="datetime64[ns]")
    if momentos.notna().any():
        _grafico(figura_calor(momentos, "Quando os defeitos acontecem — dia × hora"), "calor")
        st.caption("Turnos: 1º 05:30–15:18 · 2º a partir das 15:18.")
    with st.expander("Ver tabela por produto e turno"):
        st.dataframe(tabela, hide_index=True, width="stretch")


def _registros(dados: pd.DataFrame) -> None:
    colunas = [c for c in (
        "data_deteccao", "jit", "produto", "posto", "turno", "local_deteccao", "defeito",
        "conector", "cav1_numero", "cav1_circuitos", "cav2_numero", "cav2_circuitos",
        "operador", "tempo_deteccao_minutos", "status_saneamento",
    ) if c in dados.columns]
    st.dataframe(dados[colunas], hide_index=True, width="stretch",
                 column_config={"data_deteccao": st.column_config.DatetimeColumn(
                     "Detecção", format="DD/MM/YYYY HH:mm")})
    st.download_button("Exportar (CSV)",
                       dados[colunas].to_csv(index=False, sep=";").encode("utf-8-sig"),
                       file_name="ftq.csv", mime="text/csv", key="ftq_exportar",
                       icon=material("download"))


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
        st.success("Nenhuma pendência de saneamento.", icon=material("check_circle"))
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
            _recarregar(invalidar=True)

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
                    _recarregar(invalidar=True)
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
    if st.button("Não identificável — parar de cobrar", key=f"ftq_san_ign_{tipo}_{texto}",
                 icon=material("block")):
        try:
            mudaram = ignorar_texto(_TIPO_ALIAS[tipo], texto, email)
        except _ERROS as erro:
            _erro("Falha no saneamento.", "Não foi possível marcar", erro)
        else:
            st.session_state["ftq_mensagem"] = (
                f"'{texto}' marcado como não identificável: {mudaram} registro(s) saíram "
                "das pendências.")
            _recarregar(invalidar=True)


def _ignorados(email: str) -> None:
    try:
        tabela = listar_ignorados(email)
    except _ERROS as erro:
        _erro("Falha ao listar marcações.", "Não foi possível listar", erro)
        return
    if tabela.empty:
        return
    with st.expander(f"Marcados como não identificáveis ({len(tabela)})",
                     icon=material("block")):
        st.dataframe(tabela, hide_index=True, width="stretch",
                     column_config={"Marcado em": st.column_config.DatetimeColumn(
                         format="DD/MM/YYYY HH:mm")})
        opcoes = {f"{l['Tipo'].lower()} · {l['Texto']}": (l["Tipo"], l["Texto"])
                  for l in tabela.to_dict("records")}
        escolha = st.selectbox("Voltar a cobrar", list(opcoes), key="ftq_san_desfazer")
        if st.button("Desfazer marcação", key="ftq_san_desfazer_btn", icon=material("undo")):
            tipo, texto = opcoes[escolha]
            try:
                mudaram = desfazer_ignorado(tipo, texto, email)
            except _ERROS as erro:
                _erro("Falha no saneamento.", "Não foi possível desfazer", erro)
            else:
                st.session_state["ftq_mensagem"] = (
                    f"'{texto}' volta a ser cobrado: {mudaram} registro(s) reavaliados.")
                _recarregar(invalidar=True)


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
        _recarregar(invalidar=True)


# ---------------------------------------------------------------------------
# Tela
# ---------------------------------------------------------------------------


SECAO_SANEAMENTO = "🧹 Saneamento"
SECAO_IMPORTAR = "📥 Importar"
SECAO_ARRANQUE = "📈 Curva de arranque"
SECAO_RADAR = "🚨 Radar de surtos"
_ANALISES = {
    "📊 Painel": _painel, "🔧 Engenharia": _engenharia, SECAO_RADAR: _radar,
    "👥 Processo × Operador": _processo_operador, "⏱ Tempo até detecção": _tempo,
    "📄 Registros": _registros,
}


def secoes_ftq(usuario: Mapping[str, Any]) -> list[str]:
    secoes = [s for s in _ANALISES
              if s != "👥 Processo × Operador" or tem_permissao(usuario, PERMISSAO_OPERADOR)]
    if tem_permissao(usuario, "arranque.ver"):
        secoes.append(SECAO_ARRANQUE)
    if tem_permissao(usuario, PERMISSAO_SANEAR):
        secoes.append(SECAO_SANEAMENTO)
    if tem_permissao(usuario, PERMISSAO_IMPORTAR):
        secoes.append(SECAO_IMPORTAR)
    return secoes


@st.fragment
def _conteudo(usuario: Mapping[str, Any]) -> None:
    """Só o FTQ roda de novo ao trocar de aba ou filtro (não o app inteiro)."""
    mensagem = st.session_state.pop("ftq_mensagem", None)
    if mensagem:
        st.success(mensagem)
    secoes = secoes_ftq(usuario)
    secao = barra_abas(secoes, "ftq", gestao=(SECAO_SANEAMENTO, SECAO_IMPORTAR), icones=True)
    with area_secao("ftq", secao):
        if secao == SECAO_SANEAMENTO:
            _saneamento(usuario)
            return
        if secao == SECAO_IMPORTAR:
            _importar(usuario)
            return
        if secao == SECAO_ARRANQUE:
            tela_curva_arranque(usuario)
            return
        dados = _filtrar(usuario)
        if dados is None or dados.empty:
            return
        if secao == SECAO_RADAR:
            _radar(dados, usuario)
        else:
            _ANALISES[secao](dados)


def render_ftq(usuario: Mapping[str, Any]) -> None:
    if not tem_permissao(usuario, "ftq.ver"):
        st.error("Seu perfil não tem acesso ao FTQ.")
        return
    _conteudo(usuario)


__all__ = ["PAINEL_FTQ", "render_ftq", "secoes_ftq"]
