"""Tela do Organograma semanal nativo — Fase O, ciclos O2 e O3.

A grade mostra uma linha por pessoa e uma coluna por dia, com as horas sobre a
jornada; clicar numa célula mostra as atividades daquele dia. As regras e as
permissões ficam em ``database.organograma_store``; aqui só se esconde o que o
perfil não pode fazer.
"""

from __future__ import annotations

from datetime import date, timedelta
from html import escape
import logging
from typing import Any, Mapping

import pandas as pd
import plotly.graph_objects as go
import streamlit as st
from sqlalchemy.exc import SQLAlchemyError

from config.settings import MAX_SPREADSHEET_FILE_MB
from core.auth import tem_permissao
from core.ui_feedback import exibir_erro_operacao
from core.ui_kit import (
    AQUA,
    AZUL,
    CINZA,
    CONFIG_PLOTLY,
    LARANJA,
    SUPERFICIE,
    TINTA,
    TINTA_2,
    area_secao,
    barra_abas,
    estilizar_figura,
    kpis,
    material,
    recarregar,
)
from database.engine import url_configurada
from database.organograma_import import (
    PERMISSAO_IMPORTAR,
    executar_importacao,
    planejar_importacao,
)
from database.organograma_store import (
    DIAS,
    JORNADA_PADRAO,
    NIVEL_FOLGA,
    NIVEL_LIMITE,
    NIVEL_LIVRE,
    NIVEL_SOBRECARGA,
    PERMISSAO_EDITAR,
    PERMISSAO_VER,
    adicionar_pessoa,
    atualizar_atividade,
    atualizar_pessoa,
    cancelar_atividade,
    carregar_semana,
    copiar_semana_anterior,
    criar_atividade,
    definir_semana,
    historico_carga,
    registrar_realizados,
    semana_deslocada,
    versao_organograma,
)

logger = logging.getLogger(__name__)

SECAO_SEMANA = "📊 Semana"
SECAO_EQUIPE = "👥 Equipe"
SECAO_REALIZADO = "✅ Realizado"
SECAO_IMPORTAR = "📥 Importar semana"
SEMANAS_HISTORICO = 8
CORES_PESSOAS = (AZUL, LARANJA, AQUA, "#f2c94c")
_CORES_NIVEL = {
    NIVEL_SOBRECARGA: "224, 82, 82",
    NIVEL_LIMITE: "229, 163, 61",
    NIVEL_FOLGA: "54, 162, 105",
    NIVEL_LIVRE: "127, 140, 154",
}
_ERROS = (SQLAlchemyError, ValueError, PermissionError)
_ESTADO_SEMANA, _ESTADO_CELULA, _MENSAGEM = "org_semana", "org_celula", "org_mensagem"
_COLUNAS_GRADE = [1.7, 1, 1, 1, 1, 1]


# ---------------------------------------------------------------------------
# Apresentação (funções puras)
# ---------------------------------------------------------------------------


def horas_br(valor: float) -> str:
    """9.0 → "9"; 1.3 → "1,3"; 2.25 → "2,25"."""
    return f"{valor:.2f}".rstrip("0").rstrip(".").replace(".", ",")


def rotulo_celula(horas: float, jornada: float, nivel: str) -> str:
    if nivel == NIVEL_LIVRE:
        return f"**0 / {horas_br(jornada)} h** livre" if jornada else "**—** sem jornada"
    texto = f"**{horas_br(horas)} / {horas_br(jornada)} h** "
    if nivel == NIVEL_SOBRECARGA:
        return texto + f"▲ +{horas_br(horas - jornada)} h"
    if nivel == NIVEL_LIMITE:
        return texto + "no limite"
    return texto + f"sobra {horas_br(jornada - horas)} h"


def css_grade(carga: pd.DataFrame, selecionada: tuple[int, int] | None) -> str:
    """Cor e preenchimento de cada célula (proporção de horas sobre a jornada)."""
    regras = [
        "[class*='st-key-org_cel_'] button { min-height: 58px; padding: 4px 6px !important;"
        " border-radius: 10px !important; }",
        "[class*='st-key-org_cel_'] button p { font-size: 12.5px; line-height: 1.3; }",
        "[class*='st-key-org_cel_'] button strong { display: block; font-size: 15px; }",
    ]
    for linha in carga.itertuples(index=False):
        cor = _CORES_NIVEL[linha.nivel]
        cheio = 100 if linha.excesso > 0 else round(100 * (linha.ocupacao or 0))
        contorno = (" outline: 2px solid #ffffff; outline-offset: 1px;"
                    if selecionada == (linha.pessoa_id, linha.dia) else "")
        regras.append(
            f".st-key-org_cel_{linha.pessoa_id}_{linha.dia} button {{"
            f" border: 1px solid rgba({cor}, .75) !important;"
            f" background: linear-gradient(90deg, rgba({cor}, .38) {cheio}%,"
            f" rgba(12, 28, 47, .88) {cheio}%) !important;{contorno} }}"
        )
    return f"<style>{''.join(regras)}</style>"


def tabela_atividades(
    semana: Mapping[str, Any], celula: tuple[int, int] | None = None
) -> pd.DataFrame:
    nomes = {p["id"]: p["nome"] for p in semana["equipe"]}
    linhas = [
        {"Dia": DIAS[a["dia"] - 1], "Atividade": a["descricao"], "Horas": f"{horas_br(a['horas'])} h",
         "Responsáveis": " + ".join(nomes[p] for p in a["pessoas"])}
        for a in semana["atividades"]
        if celula is None or (celula[0] in a["pessoas"] and celula[1] == a["dia"])
    ]
    return pd.DataFrame(linhas, columns=["Dia", "Atividade", "Horas", "Responsáveis"])


def tabela_realizado(semana: Mapping[str, Any]) -> pd.DataFrame:
    """Uma linha por atividade e pessoa; sem lançamento, ``Realizado`` é vazio."""
    nomes = {p["id"]: p["nome"] for p in semana["equipe"]}
    linhas = []
    for a in semana["atividades"]:
        for pessoa_id in a["pessoas"]:
            feito = a["realizado"].get(pessoa_id)
            linhas.append({
                "atividade_id": a["id"], "pessoa_id": pessoa_id, "Dia": DIAS[a["dia"] - 1],
                "Pessoa": nomes[pessoa_id], "Atividade": a["descricao"], "Previsto": a["horas"],
                "Realizado": feito["horas"] if feito else None,
                "Motivo do desvio": feito["motivo"] if feito else "",
                "Ação corretiva / novo prazo": feito["acao"] if feito else "",
            })
    tabela = pd.DataFrame(linhas, columns=[
        "atividade_id", "pessoa_id", "Dia", "Pessoa", "Atividade", "Previsto", "Realizado",
        "Motivo do desvio", "Ação corretiva / novo prazo"])
    return tabela.astype({"Previsto": float, "Realizado": float})


def lancamentos_alterados(
    antes: pd.DataFrame, depois: pd.DataFrame
) -> list[dict[str, Any]]:
    """Linhas que mudaram na tabela editável, no formato de ``registrar_realizados``."""
    campos = {"Realizado": "horas", "Motivo do desvio": "motivo",
              "Ação corretiva / novo prazo": "acao"}

    def valores(linha) -> dict[str, Any]:
        return {campo: None if pd.isna(linha[coluna]) or linha[coluna] == "" else linha[coluna]
                for coluna, campo in campos.items()}

    alterados = []
    for (_, a), (_, d) in zip(antes.iterrows(), depois.iterrows()):
        if valores(a) != valores(d):
            alterados.append({"atividade_id": int(a["atividade_id"]),
                              "pessoa_id": int(a["pessoa_id"]), **valores(d)})
    return alterados


def figura_historico(historico: pd.DataFrame) -> go.Figure:
    """Horas empilhadas por pessoa em cada semana e a jornada da equipe.

    A cor acompanha a pessoa (ordem de cadastro); da quinta em diante, as
    pessoas entram juntas em "Demais".
    """
    dados = historico.assign(
        rotulo=[f"S{s:02d}" for s in historico["semana"]],
        chave=list(zip(historico["ano"], historico["semana"])),
    )
    semanas = dados.drop_duplicates("chave")[["chave", "rotulo"]]
    eixo = list(range(len(semanas)))
    figura = go.Figure()
    pessoas = sorted(dados["pessoa_id"].unique())
    grupos = [([p], CORES_PESSOAS[i]) for i, p in enumerate(pessoas[:len(CORES_PESSOAS)])]
    if len(pessoas) > len(CORES_PESSOAS):
        grupos.append((pessoas[len(CORES_PESSOAS):], CINZA))
    for ids, cor in grupos:
        parte = dados[dados["pessoa_id"].isin(ids)]
        nome = "Demais" if cor == CINZA else str(parte["nome"].iloc[0])
        horas = parte.groupby("chave")["horas"].sum().reindex(semanas["chave"], fill_value=0)
        figura.add_bar(
            x=eixo, y=horas.tolist(), name=nome, marker_color=cor,
            marker_line=dict(color=SUPERFICIE, width=2),
            customdata=[horas_br(h) for h in horas],
            hovertemplate=f"{escape(nome)}: %{{customdata}} h<extra></extra>",
        )
    total = dados.groupby("chave")[["horas", "jornada", "dias_sobrecarga"]].sum()
    total = total.reindex(semanas["chave"])
    figura.add_scatter(
        x=eixo, y=total["jornada"].tolist(), name="Jornada da equipe", mode="lines",
        line=dict(color=TINTA, width=2, dash="dash"),
        customdata=[horas_br(j) for j in total["jornada"]],
        hovertemplate="Jornada: %{customdata} h<extra></extra>",
    )
    for x, (_, linha) in zip(eixo, total.iterrows()):
        if linha["horas"] > 0:
            dias = int(linha["dias_sobrecarga"])
            figura.add_annotation(
                x=x, y=linha["horas"], yshift=10 if not dias else 17, showarrow=False,
                text=f"{horas_br(linha['horas'])} h" + (f"<br>▲ {dias} dia(s)" if dias else ""),
                font=dict(size=12, color="#ff8f8f" if dias else TINTA_2),
                bgcolor="#172b43", borderpad=1,  # não deixa a linha da jornada cortar o texto
            )
    estilizar_figura(figura, None, 290, barmode="stack", hovermode="x unified")
    figura.update_xaxes(tickvals=eixo, ticktext=semanas["rotulo"].tolist())
    topo = max(total["horas"].max(), total["jornada"].max(), 1)
    figura.update_yaxes(title_text="Horas", range=[0, topo * 1.2])
    return figura


# ---------------------------------------------------------------------------
# Estado e dados
# ---------------------------------------------------------------------------


@st.cache_data(show_spinner=False, max_entries=32)
def _dados(url: str, versao: tuple, email: str, ano: int, semana: int):
    return (carregar_semana(email, ano, semana),
            historico_carga(email, ano, semana, SEMANAS_HISTORICO))


def _semana_atual() -> tuple[int, int]:
    iso = date.today().isocalendar()
    return iso.year, iso.week


def _mudar_semana(passo: int | None) -> None:
    atual = st.session_state.get(_ESTADO_SEMANA) or _semana_atual()
    st.session_state[_ESTADO_SEMANA] = (
        _semana_atual() if passo is None else semana_deslocada(*atual, passo))
    st.session_state.pop(_ESTADO_CELULA, None)


def _selecionar(celula: tuple[int, int]) -> None:
    """Clicar de novo na mesma célula volta a mostrar a semana inteira."""
    if st.session_state.get(_ESTADO_CELULA) == celula:
        st.session_state.pop(_ESTADO_CELULA)
    else:
        st.session_state[_ESTADO_CELULA] = celula


def _executar(operacao, mensagem) -> None:
    """Grava, guarda a confirmação e recarrega; erro aparece no lugar."""
    try:
        resultado = operacao()
    except _ERROS as erro:
        exibir_erro_operacao(logger, "Falha ao gravar o organograma.",
                             "Não foi possível salvar", erro)
        return
    st.session_state[_MENSAGEM] = mensagem(resultado) if callable(mensagem) else mensagem
    recarregar()


# ---------------------------------------------------------------------------
# Semana
# ---------------------------------------------------------------------------


def _navegacao(semana: Mapping[str, Any]) -> None:
    anterior, titulo, proxima, atual = st.columns([1, 3, 1, 1.2], vertical_alignment="center")
    anterior.button("◀ Anterior", key="org_anterior", on_click=_mudar_semana, args=(-1,),
                    width="stretch")
    fim = semana["inicio"] + timedelta(days=4)
    titulo.markdown(
        f"<div style='text-align:center;font-size:18px;font-weight:700'>Semana "
        f"{semana['semana']} <span style='color:{TINTA_2};font-weight:400;font-size:15px'>"
        f"· {semana['inicio']:%d/%m} a {fim:%d/%m/%Y}</span></div>", unsafe_allow_html=True)
    proxima.button("Próxima ▶", key="org_proxima", on_click=_mudar_semana, args=(1,),
                   width="stretch")
    atual.button("Semana atual", key="org_atual", on_click=_mudar_semana, args=(None,),
                 width="stretch",
                 disabled=(semana["ano"], semana["semana"]) == _semana_atual())


def _indicadores(semana: Mapping[str, Any]) -> None:
    carga = semana["carga"]
    horas, jornada = float(carga["horas"].sum()), float(carga["jornada"].sum())
    sobrecarga = carga[carga["nivel"] == NIVEL_SOBRECARGA].sort_values(
        "excesso", ascending=False, kind="stable")
    contexto = "ninguém acima da jornada"
    if not sobrecarga.empty:
        pior = sobrecarga.iloc[0]
        contexto = (f"pior: {pior['nome']}, {DIAS[pior['dia'] - 1].lower()} "
                    f"(+{horas_br(pior['excesso'])} h)")
    ocupacao = horas / jornada if jornada else 0.0
    kpis([
        {"icone": "⏱️", "rotulo": "Carga da equipe", "valor": f"{horas_br(horas)} h",
         "contexto": f"de {horas_br(jornada)} h de jornada"},
        {"icone": "📈", "rotulo": "Ocupação", "valor": f"{ocupacao:.0%}",
         "contexto": "na semana", "progresso": ocupacao},
        {"icone": "🔴", "rotulo": "Dias em sobrecarga", "valor": len(sobrecarga),
         "contexto": contexto, "tom": "alerta" if len(sobrecarga) else "bom"},
        {"icone": "📋", "rotulo": "Atividades", "valor": len(semana["atividades"]),
         "contexto": "planejadas na semana"},
    ])


def _grade(semana: Mapping[str, Any], celula: tuple[int, int] | None) -> None:
    carga = semana["carga"]
    st.markdown(css_grade(carga, celula), unsafe_allow_html=True)
    cabecalho = st.columns(_COLUNAS_GRADE)
    for indice, dia in enumerate(DIAS):
        data = semana["inicio"] + timedelta(days=indice)
        hoje = " · hoje" if data == date.today() else ""
        cabecalho[indice + 1].markdown(
            f"<div style='text-align:center;font-weight:600'>{dia}<br><span style='color:"
            f"{TINTA_2};font-size:12px;font-weight:400'>{data:%d/%m}{hoje}</span></div>",
            unsafe_allow_html=True)
    for (pessoa_id, nome), grupo in carga.groupby(["pessoa_id", "nome"], sort=False):
        colunas = st.columns(_COLUNAS_GRADE, vertical_alignment="center")
        horas, jornada = grupo["horas"].sum(), grupo["jornada"].sum()
        ocupacao = f" · {horas / jornada:.0%}" if jornada else ""
        colunas[0].markdown(
            f"<div style='font-weight:700'>{escape(nome)}<br><span style='color:{TINTA_2};"
            f"font-size:12.5px;font-weight:400'>{horas_br(horas)} de {horas_br(jornada)} h"
            f"{ocupacao}</span></div>", unsafe_allow_html=True)
        for linha in grupo.itertuples(index=False):
            colunas[linha.dia].button(
                rotulo_celula(linha.horas, linha.jornada, linha.nivel),
                key=f"org_cel_{pessoa_id}_{linha.dia}", width="stretch",
                on_click=_selecionar, args=((pessoa_id, linha.dia),),
                help=f"{nome}, {DIAS[linha.dia - 1].lower()}: {linha.atividades} atividade(s)",
            )
    st.caption(":red[acima da jornada] · :orange[no limite (90% ou mais)] · :green[com folga] "
               "· clique em "
               "um dia para ver as atividades. Atividade em dupla conta as horas cheias para "
               "cada pessoa.")


def _atividades(semana: Mapping[str, Any], celula: tuple[int, int] | None) -> None:
    if celula is None:
        st.markdown("#### Atividades da semana")
    else:
        nome = next(p["nome"] for p in semana["equipe"] if p["id"] == celula[0])
        st.markdown(f"#### {nome} · {DIAS[celula[1] - 1]}")
    tabela = tabela_atividades(semana, celula)
    if tabela.empty:
        st.info("Nenhuma atividade planejada.")
        return
    st.dataframe(tabela, hide_index=True, width="stretch", column_config={
        "Horas": st.column_config.TextColumn(width="small"),
        "Dia": st.column_config.TextColumn(width="small"),
        "Atividade": st.column_config.TextColumn(width="large"),
    })


def _formulario_nova(semana, pessoas: dict[int, str], celula, email: str) -> None:
    # A célula clicada já preenche o dia e a pessoa.
    dia_padrao = celula[1] if celula else 1
    pessoas_padrao = [celula[0]] if celula and celula[0] in pessoas else []
    prefixo = f"org_nova_{semana['ano']}_{semana['semana']}_{celula}"
    with st.form(prefixo, clear_on_submit=True):
        descricao = st.text_input("Atividade *", key=f"{prefixo}_descricao", max_chars=300)
        c1, c2, c3 = st.columns([1, 1, 2])
        dia = c1.selectbox("Dia", range(1, 6), index=dia_padrao - 1, key=f"{prefixo}_dia",
                           format_func=lambda d: DIAS[d - 1])
        horas = c2.number_input("Horas", 0.1, 24.0, 1.0, 0.5, key=f"{prefixo}_horas")
        escolhidas = c3.multiselect("Responsáveis *", list(pessoas), default=pessoas_padrao,
                                    format_func=pessoas.__getitem__, key=f"{prefixo}_pessoas",
                                    placeholder="Escolha uma ou mais pessoas")
        enviado = st.form_submit_button("Adicionar atividade", type="primary")
    if enviado:
        _executar(
            lambda: criar_atividade(semana["ano"], semana["semana"], dia, descricao, horas,
                                    escolhidas, email),
            "Atividade adicionada.")


def _formulario_editar(semana, pessoas: dict[int, str], celula, email: str) -> None:
    atividades = {
        a["id"]: a for a in semana["atividades"]
        if celula is None or (celula[0] in a["pessoas"] and celula[1] == a["dia"])
    }
    if not atividades:
        st.info("Não há atividades para editar aqui.")
        return
    escolhida = st.selectbox(
        "Atividade", list(atividades), key=f"org_editar_sel_{celula}",
        format_func=lambda i: f"{DIAS[atividades[i]['dia'] - 1]} · {atividades[i]['descricao']}")
    atual = atividades[escolhida]
    # Quem saiu da equipe continua disponível na atividade em que já estava.
    todos = {p["id"]: p["nome"] for p in semana["equipe"]}
    opcoes = {**pessoas, **{p: f"{todos[p]} (fora da equipe)" for p in atual["pessoas"]
                            if p not in pessoas}}
    prefixo = f"org_editar_{escolhida}"
    with st.form(prefixo):
        descricao = st.text_input("Atividade *", atual["descricao"], max_chars=300,
                                  key=f"{prefixo}_descricao")
        c1, c2, c3 = st.columns([1, 1, 2])
        dia = c1.selectbox("Dia", range(1, 6), index=atual["dia"] - 1, key=f"{prefixo}_dia",
                           format_func=lambda d: DIAS[d - 1])
        horas = c2.number_input("Horas", 0.01, 24.0, atual["horas"], 0.5, key=f"{prefixo}_horas")
        escolhidas = c3.multiselect("Responsáveis *", list(opcoes), default=atual["pessoas"],
                                    format_func=opcoes.__getitem__, key=f"{prefixo}_pessoas")
        motivo = st.text_input("Motivo da alteração ou do cancelamento *", max_chars=500,
                               key=f"{prefixo}_motivo",
                               help="Registrado na trilha de auditoria.")
        salvar, cancelar = st.columns(2)
        salvou = salvar.form_submit_button("Salvar alterações", type="primary", width="stretch")
        cancelou = cancelar.form_submit_button("Cancelar atividade", width="stretch",
                                               help="Sai do plano, mas fica no histórico.")
    if salvou:
        _executar(
            lambda: atualizar_atividade(
                escolhida, email, motivo=motivo, dia=dia, descricao=descricao, horas=horas,
                pessoas=escolhidas),
            lambda n: f"{n} campo(s) atualizado(s)." if n else "Nenhuma alteração para salvar.")
    elif cancelou:
        _executar(lambda: cancelar_atividade(escolhida, email, motivo=motivo),
                  "Atividade cancelada.")


def _formulario_cabecalho(semana, email: str) -> None:
    prefixo = f"org_cab_{semana['ano']}_{semana['semana']}"
    with st.form(prefixo):
        c1, c2 = st.columns(2)
        responsavel = c1.text_input("Responsável", semana["responsavel"], max_chars=200,
                                    key=f"{prefixo}_responsavel")
        area = c2.text_input("Setor / área", semana["area"], max_chars=200,
                             key=f"{prefixo}_area")
        objetivo = st.text_area("Objetivo / prioridade da semana", semana["objetivo"],
                                key=f"{prefixo}_objetivo", height=80)
        if st.form_submit_button("Salvar"):
            _executar(
                lambda: definir_semana(semana["ano"], semana["semana"], email, area=area,
                                       responsavel=responsavel, objetivo=objetivo),
                "Dados da semana salvos.")


def _tela_semana(usuario: Mapping[str, Any], pode_editar: bool) -> None:
    ano, numero = st.session_state.get(_ESTADO_SEMANA) or _semana_atual()
    url = url_configurada()
    try:
        semana, historico = _dados(
            url, versao_organograma(), usuario["email"], ano, numero)
    except _ERROS as erro:
        exibir_erro_operacao(logger, "Falha ao carregar o organograma.",
                             "Não foi possível carregar a semana", erro)
        return
    _navegacao(semana)
    pessoas = {p["id"]: p["nome"] for p in semana["equipe"] if p["ativo"]}
    if semana["carga"].empty:
        st.info("A equipe ainda não foi cadastrada."
                + (f" Comece pela aba {SECAO_EQUIPE}." if pode_editar else ""))
        return
    detalhes = [f"**Responsável:** {semana['responsavel']}" if semana["responsavel"] else "",
                f"**Área:** {semana['area']}" if semana["area"] else "",
                f"**Objetivo:** {semana['objetivo']}" if semana["objetivo"] else ""]
    if any(detalhes):
        st.markdown(" · ".join(d for d in detalhes if d))
    _indicadores(semana)

    celula = st.session_state.get(_ESTADO_CELULA)
    if celula is not None and celula[0] not in set(semana["carga"]["pessoa_id"]):
        st.session_state.pop(_ESTADO_CELULA)
        celula = None
    _grade(semana, celula)

    if not semana["atividades"] and pode_editar:
        texto, botao = st.columns([3, 1.3], vertical_alignment="center")
        texto.info("Semana ainda sem atividades. Copie o plano da semana anterior ou "
                   "adicione a primeira atividade.")
        if botao.button("Copiar semana anterior", key="org_copiar", type="primary",
                        icon=material("content_copy"),
                        width="stretch"):
            _executar(lambda: copiar_semana_anterior(ano, numero, usuario["email"]),
                      lambda n: f"{n} atividade(s) copiada(s) da semana anterior.")
    else:
        _atividades(semana, celula)

    st.markdown(f"#### Carga das últimas {SEMANAS_HISTORICO} semanas")
    if historico["horas"].sum() == 0:
        st.caption("O gráfico aparece quando houver semanas com atividades.")
    else:
        st.plotly_chart(figura_historico(historico), width="stretch", config=CONFIG_PLOTLY,
                        key="org_historico")
        st.caption("▲ quantos dias alguém passou da própria jornada na semana, mesmo com a "
                   "equipe abaixo do total.")

    if pode_editar:
        if pessoas:
            with st.expander("Nova atividade", icon=material("add_circle")):
                _formulario_nova(semana, pessoas, celula, usuario["email"])
        if semana["atividades"]:
            with st.expander("Editar ou cancelar atividade", icon=material("edit")):
                _formulario_editar(semana, pessoas, celula, usuario["email"])
        with st.expander("Responsável, área e objetivo da semana", icon=material("edit_note")):
            _formulario_cabecalho(semana, usuario["email"])


# ---------------------------------------------------------------------------
# Realizado
# ---------------------------------------------------------------------------


def _indicadores_realizado(tabela: pd.DataFrame) -> None:
    feitos = tabela[tabela["Realizado"].notna()]
    previsto, realizado = float(feitos["Previsto"].sum()), float(feitos["Realizado"].sum())
    acima = feitos[feitos["Realizado"].round(2) > feitos["Previsto"].round(2)]
    nao_feitas = int((feitos["Realizado"] == 0).sum())
    diferenca = realizado - previsto
    sinal = "+" if diferenca > 0 else ("−" if diferenca < 0 else "")
    kpis([
        {"icone": "✍️", "rotulo": "Lançamentos", "valor": f"{len(feitos)} de {len(tabela)}",
         "contexto": "atividades por pessoa", "progresso": len(feitos) / len(tabela)},
        {"icone": "⏱️", "rotulo": "Realizado", "valor": f"{horas_br(realizado)} h",
         "contexto": f"de {horas_br(previsto)} h previstas nas lançadas"},
        {"icone": "↔️", "rotulo": "Diferença", "valor": f"{sinal}{horas_br(abs(diferenca))} h",
         "contexto": "realizado menos previsto",
         "tom": "alerta" if diferenca > 0 else None},
        {"icone": "🔴", "rotulo": "Acima do previsto", "valor": len(acima),
         "contexto": f"{nao_feitas} não realizada(s)",
         "tom": "alerta" if len(acima) or nao_feitas else "bom"},
    ])


def _tela_realizado(usuario: Mapping[str, Any], pode_editar: bool) -> None:
    ano, numero = st.session_state.get(_ESTADO_SEMANA) or _semana_atual()
    url = url_configurada()
    versao = versao_organograma()
    try:
        semana, _ = _dados(url, versao, usuario["email"], ano, numero)
    except _ERROS as erro:
        exibir_erro_operacao(logger, "Falha ao carregar o organograma.",
                             "Não foi possível carregar a semana", erro)
        return
    _navegacao(semana)
    tabela = tabela_realizado(semana)
    if tabela.empty:
        st.info("Esta semana não tem atividades planejadas.")
        return
    _indicadores_realizado(tabela)
    colunas = {
        "atividade_id": None, "pessoa_id": None,
        "Dia": st.column_config.TextColumn(width="small"),
        "Pessoa": st.column_config.TextColumn(width="small"),
        "Atividade": st.column_config.TextColumn(width="medium"),
        "Previsto": st.column_config.NumberColumn("Previsto (h)", width="small",
                                                 format="%.4g"),
        "Realizado": st.column_config.NumberColumn(
            "Realizado (h)", width=130, format="%.4g", min_value=0.0, max_value=24.0, step=0.01,
            help="Use 0 para atividade não realizada; apague para desfazer o lançamento."),
        "Motivo do desvio": st.column_config.TextColumn(width="medium", max_chars=500),
        "Ação corretiva / novo prazo": st.column_config.TextColumn(width="medium", max_chars=500),
    }
    if not pode_editar:
        st.dataframe(tabela, hide_index=True, width="stretch", column_config=colunas)
        return
    st.caption("Preencha direto na tabela e salve. O motivo é obrigatório quando passar do "
               "previsto ou quando a atividade não for realizada (0 h).")
    # A chave inclui a versão: depois de salvar, a tabela recomeça dos dados gravados.
    editada = st.data_editor(
        tabela, hide_index=True, width="stretch", column_config=colunas, num_rows="fixed",
        disabled=["Dia", "Pessoa", "Atividade", "Previsto"],
        key=f"org_realizado_{ano}_{numero}_{versao[0]}")
    alterados = lancamentos_alterados(tabela, editada)
    if st.button("Salvar realizado", key="org_realizado_salvar", type="primary",
                 disabled=not alterados):
        _executar(lambda: registrar_realizados(alterados, usuario["email"]),
                  lambda n: f"{n} lançamento(s) salvo(s).")
    if alterados:
        st.caption(f"{len(alterados)} linha(s) com alteração ainda não salva.")


# ---------------------------------------------------------------------------
# Importação da planilha
# ---------------------------------------------------------------------------


def _tela_importar(usuario: Mapping[str, Any]) -> None:
    st.caption("Traz uma semana da planilha “Organograma Semanal” para o sistema. Só entra em "
               "semana ainda sem atividades; as siglas (N, G…) precisam estar na aba Equipe.")
    arquivo = st.file_uploader("Planilha do organograma (.xlsx ou .xlsm)", type=["xlsx", "xlsm"],
                               key="org_importar_arquivo", max_upload_size=MAX_SPREADSHEET_FILE_MB)
    if arquivo is None:
        return
    try:
        plano = planejar_importacao(arquivo.getvalue(), arquivo.name, usuario["email"])
    except _ERROS as erro:
        exibir_erro_operacao(logger, "Falha ao ler a planilha do organograma.",
                             "Não foi possível ler a planilha", erro)
        return
    ano_atual, semana_atual = _semana_atual()
    prefixo = f"org_importar_{arquivo.file_id if hasattr(arquivo, 'file_id') else arquivo.name}"
    c1, c2 = st.columns(2)
    ano = int(c1.number_input("Ano", 2020, 2100, plano.ano or ano_atual, key=f"{prefixo}_ano"))
    semana = int(c2.number_input("Semana", 1, 53, plano.semana or semana_atual,
                                 key=f"{prefixo}_semana"))
    if plano.semana is None:
        st.warning("A planilha não informa a semana. Confira o número antes de importar.")
    st.markdown(f"**Pré-visualização:** {len(plano.atividades)} atividade(s)")
    st.dataframe(plano.tabela(), hide_index=True, width="stretch")
    if plano.pendencias:
        st.warning(f"{len(plano.pendencias)} pendência(s) para conferir.")
        st.dataframe(plano.tabela_pendencias(), hide_index=True, width="stretch")
    if st.button("Importar semana", key="org_importar_gravar", type="primary",
                 disabled=not plano.atividades):
        def gravar() -> int:
            criadas = executar_importacao(plano, ano, semana, usuario["email"])
            st.session_state[_ESTADO_SEMANA] = (ano, semana)
            st.session_state.pop(_ESTADO_CELULA, None)
            return criadas

        _executar(gravar, lambda n: f"{n} atividade(s) importada(s) para a semana {semana}. "
                                    f"Veja na aba {SECAO_SEMANA}.")


# ---------------------------------------------------------------------------
# Equipe
# ---------------------------------------------------------------------------


def _campos_jornada(prefixo: str, valores) -> list[float]:
    st.caption("Jornada em horas (0 = não trabalha no dia)")
    return [
        coluna.number_input(dia, 0.0, 24.0, float(valor), 0.5, key=f"{prefixo}_j{i}")
        for i, (coluna, dia, valor) in enumerate(zip(st.columns(5), DIAS, valores))
    ]


def _tela_equipe(usuario: Mapping[str, Any]) -> None:
    email = usuario["email"]
    ano, numero = _semana_atual()
    url = url_configurada()
    try:
        equipe = _dados(url, versao_organograma(), email, ano, numero)[0]["equipe"]
    except _ERROS as erro:
        exibir_erro_operacao(logger, "Falha ao carregar a equipe.",
                             "Não foi possível carregar a equipe", erro)
        return
    if equipe:
        st.dataframe(pd.DataFrame([
            {"Sigla": p["sigla"], "Nome": p["nome"], 
             **{dia: f"{horas_br(h)} h" for dia, h in zip(DIAS, p["jornada"])},
             "Total": f"{horas_br(sum(p['jornada']))} h", "Situação": "Ativo" if p["ativo"] else "Inativo"}
            for p in equipe
        ]), hide_index=True, width="stretch")
    else:
        st.info("Cadastre a primeira pessoa da equipe.")
    with st.expander("Nova pessoa", expanded=not equipe, icon=material("person_add")):
        with st.form("org_pessoa_nova", clear_on_submit=True):
            c1, c2 = st.columns([1, 3])
            sigla = c1.text_input("Sigla *", max_chars=10, key="org_pessoa_nova_sigla",
                                  help="A mesma usada na planilha (ex.: N, G). Não muda depois.")
            nome = c2.text_input("Nome *", max_chars=200, key="org_pessoa_nova_nome")
            jornada = _campos_jornada("org_pessoa_nova", (JORNADA_PADRAO,) * 5)
            enviado = st.form_submit_button("Adicionar à equipe", type="primary")
        if enviado:
            _executar(lambda: adicionar_pessoa(sigla, nome, email, jornada=jornada),
                      f"{nome.strip()} entrou na equipe.")
    if not equipe:
        return
    with st.expander("Editar jornada, nome ou situação", icon=material("edit")):
        por_id = {p["id"]: p for p in equipe}
        pessoa_id = st.selectbox("Pessoa", list(por_id), key="org_pessoa_sel",
                                 format_func=lambda i: por_id[i]["nome"])
        pessoa = por_id[pessoa_id]
        prefixo = f"org_pessoa_{pessoa_id}"
        with st.form(prefixo):
            nome = st.text_input("Nome *", pessoa["nome"], max_chars=200, key=f"{prefixo}_nome")
            jornada = _campos_jornada(prefixo, pessoa["jornada"])
            ativo = st.checkbox("Na equipe", pessoa["ativo"], key=f"{prefixo}_ativo",
                                help="Quem sai da equipe continua nas semanas em que já tinha "
                                     "atividades.")
            motivo = st.text_input("Motivo da alteração *", max_chars=500,
                                   key=f"{prefixo}_motivo",
                                   help="Registrado na trilha de auditoria.")
            enviado = st.form_submit_button("Salvar alterações", type="primary")
        st.caption("A jornada nova vale também para a ocupação das semanas passadas.")
        if enviado:
            _executar(
                lambda: atualizar_pessoa(pessoa_id, email, motivo=motivo, nome=nome,
                                         jornada=jornada, ativo=ativo),
                lambda n: f"{n} campo(s) atualizado(s)." if n
                else "Nenhuma alteração para salvar.")


# ---------------------------------------------------------------------------
# Entrada
# ---------------------------------------------------------------------------


def render_organograma_semanal(usuario: Mapping[str, Any]) -> None:
    if not tem_permissao(usuario, PERMISSAO_VER):
        st.error("Seu perfil não tem acesso ao organograma.")
        return
    pode_editar = tem_permissao(usuario, PERMISSAO_EDITAR)
    secoes = [SECAO_SEMANA, SECAO_REALIZADO]
    if pode_editar:
        secoes.append(SECAO_EQUIPE)
    if tem_permissao(usuario, PERMISSAO_IMPORTAR):
        secoes.append(SECAO_IMPORTAR)
    secao = barra_abas(secoes, "organograma", gestao=[SECAO_EQUIPE, SECAO_IMPORTAR])
    mensagem = st.session_state.pop(_MENSAGEM, None)
    if mensagem:
        st.success(mensagem)
    with area_secao("organograma", secao):
        if secao == SECAO_EQUIPE:
            _tela_equipe(usuario)
        elif secao == SECAO_IMPORTAR:
            _tela_importar(usuario)
        elif secao == SECAO_REALIZADO:
            _tela_realizado(usuario, pode_editar)
        else:
            _tela_semana(usuario, pode_editar)


__all__ = [
    "SECAO_EQUIPE",
    "SECAO_IMPORTAR",
    "SECAO_REALIZADO",
    "SECAO_SEMANA",
    "css_grade",
    "figura_historico",
    "horas_br",
    "lancamentos_alterados",
    "render_organograma_semanal",
    "rotulo_celula",
    "tabela_atividades",
    "tabela_realizado",
]
