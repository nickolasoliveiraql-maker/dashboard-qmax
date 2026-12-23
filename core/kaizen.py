"""Aba Kaizen de "Conectados com a qualidade" — Fase G, ciclo K1.

Resultado (meta × realizado da equipe da Qualidade) e Kaizens (lançar e
acompanhar por etapa). As regras ficam em ``database.kaizen_store``.
"""

from __future__ import annotations

from datetime import date
import hashlib
import logging
from typing import Any, Callable, Mapping

import pandas as pd
import plotly.graph_objects as go
import streamlit as st
from sqlalchemy.exc import SQLAlchemyError

from core.auth import TAMANHO_MINIMO_MOTIVO, tem_permissao
from core.cartoes_visual import MESES
from core.ui_feedback import confirmar_acao_sensivel, exibir_erro_operacao
from core.ui_kit import (
    AZUL,
    CONFIG_PLOTLY,
    OURO,
    COR_BOM,
    COR_INFO,
    COR_NEUTRO,
    COR_OBSERVAR,
    area_secao,
    barra_abas,
    colorir,
    estilizar_figura,
    kpis,
    material,
    recarregar,
    rotulo_material,
)
from database.cartoes_store import buscar_observador
from database.engine import url_configurada
from database.kaizen_store import (
    CANCELADO,
    ETAPA_ANDAMENTO,
    ETAPA_CONCLUIDO,
    ETAPA_IDEIA,
    ETAPAS,
    PERMISSAO_EDITAR,
    atualizar_kaizen,
    calcular_resultado,
    cancelar_kaizen,
    carregar_kaizen,
    criar_kaizen,
    definir_meta,
    incluir_participantes,
    mudar_etapa,
    retirar_participante,
    sugestoes_participantes,
    versao_kaizen,
)

logger = logging.getLogger(__name__)

_ERROS = (SQLAlchemyError, ValueError, PermissionError)
_ABA_RESULTADO = "🏁 Resultado"
_ABA_LISTA = "💡 Kaizens"
_TODOS = "TODOS"
_ROTULOS = {
    ETAPA_IDEIA: "Ideia", ETAPA_ANDAMENTO: "Em andamento",
    ETAPA_CONCLUIDO: "Concluído", CANCELADO: "Cancelado",
}
_COR_ETAPA = {"Ideia": COR_INFO, "Em andamento": COR_OBSERVAR, "Concluído": COR_BOM,
              "Cancelado": COR_NEUTRO}
_MENSAGEM = "kz_mensagem"


def _erro(mensagem: str, erro: Exception) -> None:
    exibir_erro_operacao(logger, f"Kaizen: {mensagem}.", mensagem, erro)


def _executar(acao: Callable[[], Any], sucesso: str, falha: str) -> None:
    try:
        acao()
    except _ERROS as erro:
        _erro(falha, erro)
    else:
        st.session_state[_MENSAGEM] = sucesso
        recarregar()


def _motivo_ok(texto: str) -> bool:
    return len((texto or "").strip()) >= TAMANHO_MINIMO_MOTIVO


@st.cache_data(ttl=600, max_entries=8, show_spinner=False)
def _em_cache(database_url: str, versao: tuple, email: str) -> dict[str, Any]:
    return carregar_kaizen(email)


# ---------------------------------------------------------------------------
# Figuras
# ---------------------------------------------------------------------------


def figura_pessoas(pessoas: pd.DataFrame, meta: int, ano: int) -> go.Figure:
    dados = pessoas.sort_values(["Concluídos", "Pessoa"], ascending=[True, False])
    maximo = max(int(dados["Concluídos"].max()), meta)
    figura = go.Figure(go.Bar(
        x=dados["Concluídos"], y=dados["Pessoa"], orientation="h", marker_color=AZUL,
        showlegend=False, hovertemplate="%{y}: %{x} concluído(s)<extra></extra>",
    ))
    figura.add_scatter(
        x=[maximo * 1.04] * len(dados), y=dados["Pessoa"], mode="text", showlegend=False,
        text=[f"{c} de {meta}" for c in dados["Concluídos"]], textposition="middle right",
        hoverinfo="skip", cliponaxis=False,
    )
    figura.add_vline(x=meta, line=dict(color=OURO, width=2, dash="dot"))
    estilizar_figura(figura, f"Concluídos por pessoa em {ano} (linha = meta de {meta})",
                     max(220, 32 * len(dados) + 70))
    figura.update_xaxes(visible=False, range=[0, maximo * 1.18])
    figura.update_yaxes(automargin=True, showgrid=False)
    return figura


def figura_mensal(mensal: list[int], meta_total: int, ano: int, hoje: date) -> go.Figure:
    valores = [v if date(ano, m, 1) <= hoje else None for m, v in enumerate(mensal, 1)]
    figura = go.Figure(go.Bar(
        x=MESES, y=valores, name="Concluídos", marker_color=AZUL,
        text=["" if not v else str(v) for v in valores], textposition="inside",
        insidetextanchor="middle", textfont_color="#ffffff", hovertemplate="%{x}: %{y} concluído(s)<extra></extra>",
    ))
    figura.add_scatter(
        x=MESES, y=[meta_total / 12] * 12, mode="lines", name="Ritmo da meta",
        line=dict(color=OURO, width=2, dash="dot"),
        hovertemplate="ritmo da meta: %{y:.0f} por mês<extra></extra>",
    )
    estilizar_figura(figura, f"Concluídos por mês em {ano}", 320)
    figura.update_xaxes(type="category")
    figura.update_yaxes(title_text="Kaizens", rangemode="tozero")
    return figura


# ---------------------------------------------------------------------------
# Resultado
# ---------------------------------------------------------------------------


def _tela_resultado(usuario: Mapping[str, Any], dados: Mapping[str, Any]) -> None:
    hoje = date.today()
    editar = tem_permissao(usuario, PERMISSAO_EDITAR)
    coluna, _ = st.columns([1, 3])
    ano = coluna.selectbox("Ano", [hoje.year + 1, hoje.year, hoje.year - 1], index=1,
                           key="kz_ano")
    r = calcular_resultado(dados, ano, hoje)
    pessoas = r["pessoas"]
    if pessoas.empty:
        st.info("Nenhum participante na lista ainda."
                + (" Inclua a equipe abaixo para começar." if editar else ""))
    else:
        atingimento = r["concluidos"] / r["meta_total"]
        diferenca = r["concluidos"] - r["esperado"]
        sem_nenhum = int((pessoas["Concluídos"] == 0).sum())
        kpis([
            {"icone": "✅", "rotulo": "Concluídos", "valor": r["concluidos"],
             "contexto": f"em {ano}"},
            {"icone": "🎯", "rotulo": "Meta da equipe", "valor": r["meta_total"],
             "contexto": f"{r['meta_pessoa']} por pessoa × {len(pessoas)}"},
            {"icone": "📈", "rotulo": "Atingimento", "valor": f"{atingimento:.0%}",
             "contexto": f"esperado até hoje: {r['esperado']}", "progresso": atingimento,
             "tom": "bom" if diferenca >= 0
             else "atencao" if r["concluidos"] >= 0.8 * r["esperado"] else "alerta"},
            {"icone": "🔧", "rotulo": "Em aberto", "valor": r["andamento"] + r["ideias"],
             "contexto": f"{r['andamento']} em andamento, {r['ideias']} ideia(s)"},
            {"icone": "👤", "rotulo": "Sem Kaizen", "valor": sem_nenhum,
             "contexto": "pessoa(s) sem nenhum concluído" if sem_nenhum else "todos já concluíram",
             "tom": "atencao" if sem_nenhum else "bom"},
        ])
        if r["fora"]:
            st.caption(f"Mais {r['fora']} concluído(s) por quem já saiu da lista; não entram na meta.")
        st.plotly_chart(figura_pessoas(pessoas, r["meta_pessoa"], ano), width="stretch",
                        config=CONFIG_PLOTLY, key="kz_fig_pessoas")
        st.plotly_chart(figura_mensal(r["mensal"], r["meta_total"], ano, hoje), width="stretch",
                        config=CONFIG_PLOTLY, key="kz_fig_mes")
    if editar:
        _gestao(usuario, ano, r["meta_pessoa"], pessoas)


def _gestao(usuario: Mapping[str, Any], ano: int, meta: int, pessoas: pd.DataFrame) -> None:
    email = usuario["email"]
    with st.expander("Participantes", expanded=pessoas.empty, icon=material("groups")):
        try:
            sugestoes = sugestoes_participantes(email)
        except _ERROS as erro:
            _erro("Não foi possível carregar os colaboradores", erro)
            return
        versao = hashlib.sha1(",".join(map(str, pessoas["id"])).encode()).hexdigest()[:8]
        c1, c2 = st.columns([2, 1])
        escolhidos = c1.multiselect("Incluir pessoas da Qualidade", list(sugestoes),
                                    format_func=sugestoes.__getitem__, key=f"kz_inc_{versao}",
                                    placeholder="Busque pelo nome")
        matricula = c2.text_input("Ou pela matrícula", key=f"kz_inc_mat_{versao}")
        pessoa = None
        if matricula.strip():
            try:
                pessoa = buscar_observador(matricula, email)
            except _ERROS as erro:
                _erro("Não foi possível buscar a matrícula", erro)
            c2.caption(pessoa["descricao"] if pessoa else "Matrícula não encontrada.")
        novos = [*escolhidos, *([pessoa["id"]] if pessoa else [])]
        if st.button("Incluir na lista", key="kz_inc_btn", disabled=not novos):
            _executar(lambda: incluir_participantes(novos, email), "Lista atualizada.",
                      "Não foi possível incluir")
        if not pessoas.empty:
            nomes = dict(zip(pessoas["id"], pessoas["Pessoa"]))
            c3, c4 = st.columns(2)
            saiu = c3.selectbox("Retirar da lista", list(nomes), index=None,
                                format_func=nomes.__getitem__, key=f"kz_ret_{versao}",
                                placeholder="Quem saiu da equipe")
            motivo = c4.text_input("Motivo (obrigatório)", key=f"kz_ret_mot_{versao}")
            if st.button("Retirar", key="kz_ret_btn",
                         disabled=saiu is None or not _motivo_ok(motivo)):
                _executar(lambda: retirar_participante(saiu, email, motivo=motivo),
                          f"{nomes[saiu]} saiu da lista.", "Não foi possível retirar")
    with st.expander(f"Meta por pessoa em {ano}", icon=material("flag")):
        c1, c2 = st.columns([1, 2])
        nova = c1.number_input("Kaizens por pessoa no ano", min_value=1, max_value=365, step=1,
                               value=meta, key=f"kz_meta_{ano}")
        motivo = c2.text_input("Motivo (obrigatório)", key=f"kz_meta_mot_{ano}")
        if st.button("Salvar meta", key="kz_meta_btn",
                     disabled=nova == meta or not _motivo_ok(motivo)):
            _executar(lambda: definir_meta(ano, nova, email, motivo=motivo), "Meta salva.",
                      "Não foi possível salvar a meta")


# ---------------------------------------------------------------------------
# Lista e lançamento
# ---------------------------------------------------------------------------


def _novo_kaizen(usuario: Mapping[str, Any], pessoas: pd.DataFrame) -> None:
    with st.expander("Novo Kaizen", icon=material("add_circle")):
        if pessoas.empty:
            st.info(f"Inclua os participantes em “{_ABA_RESULTADO.split(' ', 1)[1]}” antes de lançar.")
            return
        nomes = dict(zip(pessoas["id"], pessoas["Pessoa"]))
        # O número muda a cada lançamento: o formulário só limpa se deu certo.
        with st.form(f"kz_form_{st.session_state.get('kz_form_n', 0)}"):
            c1, c2, c3 = st.columns([2, 1.2, 1])
            pessoa = c1.selectbox("Pessoa *", list(nomes), index=None,
                                  format_func=nomes.__getitem__, placeholder="Selecione")
            etapa = c2.selectbox("Etapa *", ETAPAS, format_func=_ROTULOS.__getitem__)
            quando = c3.date_input("Data da etapa *", value=date.today(),
                                   max_value=date.today(), format="DD/MM/YYYY")
            c4, c5 = st.columns([2, 1.2])
            titulo = c4.text_input("Título *", max_chars=300)
            area = c5.text_input("Área *", max_chars=300)
            c6, c7 = st.columns(2)
            antes = c6.text_area("Como era antes")
            resultado = c7.text_area("Resultado (obrigatório se concluído)")
            ganho = st.text_input("Ganho (opcional: tempo, custo, segurança...)")
            enviado = st.form_submit_button("Lançar Kaizen", type="primary")
        if enviado:
            try:
                numero = criar_kaizen({
                    "colaborador_id": pessoa, "etapa": etapa, "data": quando, "titulo": titulo,
                    "area": area, "antes": antes, "resultado": resultado, "ganho": ganho,
                }, usuario["email"])
            except _ERROS as erro:
                _erro("Não foi possível lançar o Kaizen", erro)
            else:
                st.session_state["kz_form_n"] = st.session_state.get("kz_form_n", 0) + 1
                st.session_state[_MENSAGEM] = f"Kaizen nº {numero} lançado."
                recarregar()


def _tela_lista(usuario: Mapping[str, Any], dados: Mapping[str, Any]) -> None:
    editar = tem_permissao(usuario, PERMISSAO_EDITAR)
    if editar:
        _novo_kaizen(usuario, dados["participantes"])
    lista = dados["kaizens"]
    if lista.empty:
        st.info("Nenhum Kaizen lançado ainda.")
        return
    c1, c2 = st.columns([1, 2])
    pessoa = c1.selectbox("Pessoa", ["Todas", *sorted(lista["Pessoa"].unique())], key="kz_pessoa")
    busca = " ".join(c2.text_input("Buscar", placeholder="Título, área ou resultado",
                                   key="kz_busca").split()).casefold()
    if pessoa != "Todas":
        lista = lista[lista["Pessoa"] == pessoa]
    if busca:
        texto = (lista["Título"] + " " + lista["Área"] + " " + lista["Resultado"]).str.casefold()
        lista = lista[texto.str.contains(busca, regex=False)]
    contagem = lista["Etapa"].value_counts()
    etapa = st.pills(
        "Etapa", [_TODOS, *_ROTULOS], default=_TODOS, key="kz_etapa",
        label_visibility="collapsed",
        format_func=lambda e: f"Todos · {len(lista)}" if e == _TODOS
        else f"{_ROTULOS[e]} · {int(contagem.get(e, 0))}",
    ) or _TODOS
    if etapa != _TODOS:
        lista = lista[lista["Etapa"] == etapa]
    if lista.empty:
        st.info("Nenhum Kaizen para os filtros selecionados.")
        return
    # A chave muda com as linhas exibidas: a seleção nunca passa para outro Kaizen.
    linhas_chave = ",".join(f"{n}{e}" for n, e in zip(lista["Nº"], lista["Etapa"]))
    assinatura = hashlib.sha1(linhas_chave.encode()).hexdigest()[:12]
    data = st.column_config.TextColumn(width=100)
    evento = st.dataframe(
        colorir(lista[["Nº", "Etapa", "Concluído em", "Pessoa", "Título", "Área", "Ideia em"]]
        .assign(Etapa=lista["Etapa"].map(_ROTULOS),
                # Texto: célula vazia apareceria como "None" no Streamlit.
                **{c: lista[c].map(lambda d: d.strftime("%d/%m/%Y") if pd.notna(d) else "—")
                   for c in ("Concluído em", "Ideia em")}), {"Etapa": _COR_ETAPA}),
        hide_index=True, width="stretch", on_select="rerun", selection_mode="single-row",
        key=f"kz_tabela_{assinatura}",
        column_config={"Nº": st.column_config.NumberColumn(width=50),
                       "Pessoa": st.column_config.TextColumn(width="medium"),
                       "Título": st.column_config.TextColumn(width=260),
                       "Ideia em": data, "Concluído em": data,
                       "Área": st.column_config.TextColumn(width="small")},
    )
    linhas = evento.selection.rows if evento is not None else []
    if linhas and linhas[0] < len(lista):
        _detalhe(usuario, lista.iloc[linhas[0]].to_dict(), editar)
    else:
        st.caption(":material/touch_app: Clique na caixa à esquerda de uma linha para abrir o Kaizen.")
    st.download_button(
        "Exportar lista (CSV)",
        lista.drop(columns="colaborador_id").to_csv(index=False, sep=";").encode("utf-8-sig"),
        file_name=f"kaizens_{date.today():%Y%m%d}.csv", mime="text/csv", key="kz_exportar",
        icon=material("download"),
    )


def _detalhe(usuario: Mapping[str, Any], kaizen: Mapping[str, Any], editar: bool) -> None:
    with st.container(border=True):
        st.markdown(f"#### Kaizen nº {int(kaizen['Nº'])} · {_ROTULOS[kaizen['Etapa']]}")
        # st.text: o conteúdo é digitado por usuários, não é markdown.
        st.text(f"{kaizen['Título']} — {kaizen['Pessoa']} · {kaizen['Área']}")
        esquerda, direita = st.columns(2)
        for coluna, campos in ((esquerda, ("Antes", "Ganho")),
                               (direita, ("Resultado", "Motivo do cancelamento"))):
            for campo in campos:
                if str(kaizen[campo] or "").strip():
                    coluna.caption(campo)
                    coluna.text(str(kaizen[campo]))
        if editar and kaizen["Etapa"] != CANCELADO:
            _acoes(usuario["email"], kaizen)


def _acoes(email: str, kaizen: Mapping[str, Any]) -> None:
    numero, atual = int(kaizen["Nº"]), kaizen["Etapa"]
    posicao = ETAPAS.index(atual)
    nomes = (["➡ Avançar"] if posicao < 2 else []) + ["✏️ Corrigir"] \
        + (["↩ Voltar etapa"] if posicao else []) + ["✖ Cancelar"]
    abas = dict(zip(nomes, st.tabs([rotulo_material(n) for n in nomes])))
    if posicao < 2:
        with abas["➡ Avançar"]:
            c1, c2 = st.columns(2)
            seguintes = ETAPAS[posicao + 1:]
            nova = c1.selectbox("Nova etapa", seguintes, format_func=_ROTULOS.__getitem__,
                                key=f"kz_av_{numero}_{atual}")
            quando = c2.date_input("Data", value=date.today(), max_value=date.today(),
                                   format="DD/MM/YYYY", key=f"kz_av_data_{numero}_{atual}")
            resultado = ganho = None
            if nova == ETAPA_CONCLUIDO:
                resultado = st.text_area("Resultado (obrigatório)", value=kaizen["Resultado"],
                                         key=f"kz_av_res_{numero}")
                ganho = st.text_input("Ganho (opcional)", value=kaizen["Ganho"],
                                      key=f"kz_av_ganho_{numero}")
            if st.button("Salvar etapa", type="primary", key=f"kz_av_btn_{numero}",
                         disabled=nova == ETAPA_CONCLUIDO and len(resultado.strip()) < 5):
                _executar(lambda: mudar_etapa(numero, nova, email, quando=quando,
                                              resultado=resultado, ganho=ganho),
                          f"Kaizen {numero}: {_ROTULOS[nova]}.", "Não foi possível avançar")
    with abas["✏️ Corrigir"]:
        c1, c2 = st.columns([2, 1])
        novos = {
            "titulo": c1.text_input("Título", kaizen["Título"], key=f"kz_ed_tit_{numero}"),
            "area": c2.text_input("Área", kaizen["Área"], key=f"kz_ed_area_{numero}"),
            "antes": st.text_area("Como era antes", kaizen["Antes"], key=f"kz_ed_ant_{numero}"),
            "resultado": st.text_area("Resultado", kaizen["Resultado"],
                                      key=f"kz_ed_res_{numero}_{atual}"),
            "ganho": st.text_input("Ganho", kaizen["Ganho"], key=f"kz_ed_gan_{numero}_{atual}"),
        }
        motivo = st.text_input("Motivo (obrigatório)", key=f"kz_ed_mot_{numero}")
        if st.button("Salvar correção", key=f"kz_ed_btn_{numero}",
                     disabled=not _motivo_ok(motivo)):
            _executar(lambda: atualizar_kaizen(numero, novos, email, motivo=motivo),
                      f"Kaizen {numero} corrigido.", "Não foi possível corrigir")
    if posicao:
        with abas["↩ Voltar etapa"]:
            anterior = ETAPAS[posicao - 1]
            motivo_v = st.text_input("Motivo (obrigatório)", key=f"kz_vo_mot_{numero}_{atual}")
            if st.button(f"Voltar para {_ROTULOS[anterior]}", key=f"kz_vo_btn_{numero}",
                         disabled=not _motivo_ok(motivo_v)):
                _executar(lambda: mudar_etapa(numero, anterior, email, motivo=motivo_v),
                          f"Kaizen {numero}: {_ROTULOS[anterior]}.", "Não foi possível voltar")
    with abas["✖ Cancelar"]:
        motivo_c = st.text_input("Motivo do cancelamento (obrigatório)",
                                 key=f"kz_ca_mot_{numero}")
        confirmar = confirmar_acao_sensivel(f"kz_ca_conf_{numero}",
                                            f"o cancelamento do Kaizen {numero}")
        if st.button("Cancelar Kaizen", key=f"kz_ca_btn_{numero}",
                     disabled=not (confirmar and _motivo_ok(motivo_c))):
            _executar(lambda: cancelar_kaizen(numero, email, motivo=motivo_c),
                      f"Kaizen {numero} cancelado.", "Não foi possível cancelar")


def tela_kaizen(usuario: Mapping[str, Any]) -> None:
    mensagem = st.session_state.pop(_MENSAGEM, None)
    if mensagem:
        st.success(mensagem)
    try:
        dados = _em_cache(url_configurada(), versao_kaizen(), usuario["email"])
    except _ERROS as erro:
        _erro("Não foi possível carregar os Kaizens", erro)
        return
    aba = barra_abas([_ABA_RESULTADO, _ABA_LISTA], "kaizen")
    with area_secao("kaizen", aba):
        (_tela_resultado if aba == _ABA_RESULTADO else _tela_lista)(usuario, dados)


__all__ = ["figura_mensal", "figura_pessoas", "tela_kaizen"]
