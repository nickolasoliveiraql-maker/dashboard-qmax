"""Aba "Curva de arranque" do FTQ — ciclo A2 (cadastro e curva teórica).

As contas ficam em ``core.arranque_calculo`` (exatas, em Decimal); o banco em
``database.arranque_store``. Esta tela só arredonda na exibição, como a
folha EAEW_0-3_CS_POR_00-51-F01.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
import logging
from typing import Any, Callable, Mapping

import plotly.graph_objects as go
import streamlit as st
from sqlalchemy.exc import SQLAlchemyError

from core.arranque_calculo import (
    DIAS_POR_CURVA,
    FATORES,
    MELHORIA_PADRAO,
    CurvaTeorica,
    arredondar,
    curva_por_dias,
    decimal_exato,
)
from core.auth import TAMANHO_MINIMO_MOTIVO, tem_permissao
from core.ui_feedback import exibir_erro_operacao
from core.ui_kit import AZUL, CONFIG_PLOTLY, estilizar_figura, kpis, recarregar
from database.arranque_store import (
    CONDICOES,
    PERMISSAO_EDITAR,
    atualizar_projeto,
    carregar_arranque,
    criar_projeto,
    mudar_situacao,
    opcoes_pns,
    teorica_de,
    versao_arranque,
)
from database.engine import url_configurada

logger = logging.getLogger(__name__)

_ERROS = (SQLAlchemyError, ValueError, PermissionError)
_MENSAGEM = "arr_mensagem"
_DIAS = sorted(DIAS_POR_CURVA.values(), reverse=True)


# ---------------------------------------------------------------------------
# Formatação (só na exibição)
# ---------------------------------------------------------------------------


def ppm_br(valor: Decimal, casas: int = 0) -> str:
    """Arredonda meio para cima (como o Excel) e usa o ponto como milhar."""
    texto = f"{arredondar(valor, casas):,.{casas}f}"
    return texto.replace(",", "§").replace(".", ",").replace("§", ".")


def fator_br(valor: Decimal) -> str:
    return format(valor.normalize(), "f").replace(".", ",")


def percentual_br(fracao: Decimal) -> str:
    return fator_br(fracao * 100) + "%"


def _rotulo_condicao(codigo: str, curto: bool = False) -> str:
    descricao, fator = FATORES[codigo[0]][1][codigo]
    if curto:
        descricao = descricao.split(" (")[0]
    return f"{codigo} — {descricao} · ×{fator_br(fator)}"


def _rotulo_curto(codigo: str) -> str:
    return _rotulo_condicao(codigo, curto=True)


def _erro(mensagem: str, erro: Exception) -> None:
    exibir_erro_operacao(logger, f"Curva de arranque: {mensagem}.", mensagem, erro)


def _executar(acao: Callable[[], Any], sucesso: str, falha: str) -> None:
    try:
        acao()
    except _ERROS as erro:
        _erro(falha, erro)
    else:
        st.session_state[_MENSAGEM] = sucesso
        st.session_state["arr_form_n"] = st.session_state.get("arr_form_n", 0) + 1
        recarregar()


def _motivo_ok(texto: str) -> bool:
    return len((texto or "").strip()) >= TAMANHO_MINIMO_MOTIVO


@st.cache_data(ttl=600, max_entries=8, show_spinner=False)
def _em_cache(database_url: str, versao: tuple, email: str) -> list[dict[str, Any]]:
    return carregar_arranque(email)


# ---------------------------------------------------------------------------
# Figura
# ---------------------------------------------------------------------------


def figura_curva(teorica: CurvaTeorica, nome: str) -> go.Figure:
    dias = list(range(1, teorica.dias + 1))
    valores = [float(v) for v in teorica.valores]  # float só para desenhar
    textos = [ppm_br(v) for v in teorica.valores]
    figura = go.Figure(go.Scatter(
        x=dias, y=valores, mode="lines", line=dict(color=AZUL, width=2), showlegend=False,
        customdata=textos, hovertemplate="Dia %{x}: meta de %{customdata} PPM<extra></extra>",
    ))
    figura.add_scatter(
        x=[dias[0], dias[-1]], y=[valores[0], valores[-1]], mode="markers+text",
        marker=dict(color=AZUL, size=9, line=dict(color="#ffffff", width=2)),
        text=[textos[0], textos[-1]], textposition=["top right", "top left"],
        showlegend=False, hoverinfo="skip", cliponaxis=False,
    )
    estilizar_figura(figura, f"Curva teórica — {nome} (curva {teorica.curva}, "
                             f"{teorica.dias} dias de produção)", 340)
    figura.update_xaxes(title_text="Dia de produção", dtick=5 if teorica.dias > 10 else 1,
                        range=[0.5, teorica.dias + 0.5], showgrid=False)
    figura.update_yaxes(title_text="FTQ (PPM)", rangemode="tozero", tickformat=",.0f",
                        separatethousands=True)
    figura.update_layout(separators=",.")
    return figura


# ---------------------------------------------------------------------------
# Formulário (sem st.form: a prévia acompanha cada escolha)
# ---------------------------------------------------------------------------


def _formulario(chave: str, base: Mapping[str, Any] | None, pns_ftq: list[str]
                ) -> tuple[dict[str, Any], CurvaTeorica | None]:
    base = base or {}
    c1, c2 = st.columns([2, 1])
    nome = c1.text_input("Projeto *", value=base.get("nome", ""), max_chars=200,
                         key=f"{chave}_nome", placeholder="Ex.: Body 01 MY27.5")
    inicio = c2.date_input("Início da produção *", value=base.get("data_inicio", date.today()),
                           format="DD/MM/YYYY", key=f"{chave}_inicio")
    atuais = list(base.get("pns", []))
    escolhidos = st.multiselect(
        "PNs do projeto * (PN cliente, como aparece no FTQ)",
        sorted(set(pns_ftq) | set(atuais)), default=atuais, accept_new_options=True,
        key=f"{chave}_pns", placeholder="Escolha ou digite o PN e tecle Enter",
        help="Os defeitos do FTQ destes PNs formam a curva real (ciclo A3).")
    c3, c4 = st.columns([1, 2])
    ftq = c3.number_input(
        "FTQ do processo semelhante (PPM) *", min_value=0.0, step=100.0, format="%.2f",
        value=float(base["ftq_semelhante"]) if base.get("ftq_semelhante") else None,
        key=f"{chave}_ftq")
    dias = c4.selectbox(
        "Dias de aprendizagem (da curva da engenharia) *", _DIAS,
        index=_DIAS.index(int(base["dias"])) if base.get("dias") else 0,
        format_func=lambda d: f"{d} dias — curva {curva_por_dias(d)}", key=f"{chave}_dias")
    colunas = st.columns(4)
    condicoes = {}
    for coluna, campo in zip(colunas, CONDICOES):
        letra = campo[-1].upper()
        titulo, niveis = FATORES[letra]
        codigos = list(niveis)
        atual = base.get(campo)
        condicoes[campo] = coluna.selectbox(
            f"{letra} — {titulo} *", codigos,
            index=codigos.index(atual) if atual in codigos else None,
            format_func=_rotulo_curto, key=f"{chave}_{campo}", placeholder="Selecione",
            help="  \n".join(_rotulo_condicao(c) for c in codigos))
    padrao = MELHORIA_PADRAO[curva_por_dias(dias)]
    c5, c6 = st.columns([1, 2])
    automatica = c5.toggle(f"Melhoria automática ({percentual_br(padrao)})",
                           value=not base.get("melhoria_manual"), key=f"{chave}_auto",
                           help="Nota 2, item F: 35% nas curvas 1–3, 20% nas 4–6, 10% nas 7–8.")
    manual = ""
    if not automatica:
        inicial = (Decimal(base["melhoria_manual"]) if base.get("melhoria_manual")
                   else padrao) * 100
        percentual = c6.number_input("Melhoria manual (%)", min_value=0.0, max_value=99.99,
                                     step=0.5, format="%.2f", value=float(inicial),
                                     key=f"{chave}_manual")
        manual = format(decimal_exato(percentual) / 100, "f")
    observacao = st.text_input("Observação", value=base.get("observacao", ""), max_chars=2000,
                               key=f"{chave}_obs")
    dados = {"nome": nome, "data_inicio": inicio, "pns": escolhidos, "dias": dias,
             "ftq_semelhante": "" if ftq is None else repr(ftq), "melhoria_manual": manual,
             "observacao": observacao, **condicoes}
    teorica = None
    if ftq and all(condicoes.values()):
        try:
            teorica = teorica_de(dados)
        except ValueError as erro:
            st.warning(str(erro))
    if teorica is not None:
        st.caption(
            f"Prévia: fator {fator_br(teorica.fator_total)} → valor inicial "
            f"**{ppm_br(teorica.inicial)} PPM**, valor final **{ppm_br(teorica.final)} PPM** "
            f"(melhoria de {percentual_br(teorica.melhoria)}) em {teorica.dias} dias de produção.")
    return dados, teorica


def _novo(usuario: Mapping[str, Any], pns_ftq: list[str], aberto: bool) -> None:
    with st.expander("➕ Novo projeto", expanded=aberto):
        dados, teorica = _formulario(f"arr_novo_{st.session_state.get('arr_form_n', 0)}",
                                     None, pns_ftq)
        if st.button("Cadastrar projeto", type="primary", key="arr_novo_btn",
                     disabled=teorica is None or not dados["pns"] or len(dados["nome"].strip()) < 3):
            _executar(lambda: criar_projeto(dados, usuario["email"]),
                      f"Projeto {dados['nome'].strip()} cadastrado.",
                      "Não foi possível cadastrar o projeto")


def _gestao(usuario: Mapping[str, Any], projeto: Mapping[str, Any], pns_ftq: list[str]) -> None:
    email, versao = usuario["email"], f"{projeto['id']}_{st.session_state.get('arr_form_n', 0)}"
    if projeto["ativo"]:
        with st.expander("✏️ Corrigir projeto"):
            dados, teorica = _formulario(f"arr_ed_{versao}", projeto, pns_ftq)
            motivo = st.text_input("Motivo da correção (obrigatório)", key=f"arr_ed_mot_{versao}")
            if st.button("Salvar correção", key=f"arr_ed_btn_{projeto['id']}",
                         disabled=teorica is None or not dados["pns"] or not _motivo_ok(motivo)):
                _executar(lambda: atualizar_projeto(projeto["id"], dados, email, motivo=motivo),
                          "Projeto corrigido.", "Não foi possível corrigir o projeto")
    rotulo = "⏸ Encerrar projeto" if projeto["ativo"] else "▶ Reabrir projeto"
    with st.expander(rotulo):
        motivo = st.text_input("Motivo (obrigatório)", key=f"arr_sit_mot_{versao}")
        if st.button(rotulo[2:], key=f"arr_sit_btn_{projeto['id']}",
                     disabled=not _motivo_ok(motivo)):
            _executar(lambda: mudar_situacao(projeto["id"], not projeto["ativo"], email,
                                             motivo=motivo),
                      "Projeto " + ("encerrado." if projeto["ativo"] else "reaberto."),
                      "Não foi possível mudar a situação do projeto")


# ---------------------------------------------------------------------------
# Tela
# ---------------------------------------------------------------------------


def _curva(projeto: Mapping[str, Any]) -> None:
    try:
        teorica = teorica_de(projeto)
    except ValueError as erro:
        _erro("O projeto tem dados inválidos", erro)
        return
    kpis([
        {"icone": "🚀", "rotulo": "Valor inicial", "valor": f"{ppm_br(teorica.inicial)} PPM",
         "contexto": f"semelhante {ppm_br(teorica.ftq_semelhante)} × fator "
                     f"{fator_br(teorica.fator_total)}"},
        {"icone": "🎯", "rotulo": "Valor final", "valor": f"{ppm_br(teorica.final)} PPM",
         "contexto": f"melhoria de {percentual_br(teorica.melhoria)} "
                     + ("(manual)" if teorica.melhoria_manual else "(automática)")},
        {"icone": "📅", "rotulo": "Aprendizagem", "valor": f"{teorica.dias} dias",
         "contexto": f"curva {teorica.curva} · início em {projeto['data_inicio']:%d/%m/%Y}"},
        {"icone": "🔖", "rotulo": "PNs", "valor": len(projeto["pns"]),
         "contexto": ", ".join(projeto["pns"][:3]) + (" …" if len(projeto["pns"]) > 3 else "")},
    ])
    st.caption("Condições: " + " · ".join(_rotulo_condicao(projeto[c]) for c in CONDICOES)
               + (f" — {projeto['observacao']}" if projeto.get("observacao") else ""))
    st.plotly_chart(figura_curva(teorica, projeto["nome"]), width="stretch",
                    config=CONFIG_PLOTLY, key=f"arr_fig_{projeto['id']}")
    with st.expander(f"📋 Meta de cada dia de produção ({teorica.dias} dias)"):
        st.dataframe(
            {"Dia de produção": list(range(1, teorica.dias + 1)),
             "Meta (PPM)": [ppm_br(v) for v in teorica.valores]},
            hide_index=True, width=360, height=min(38 + 35 * teorica.dias, 460),
            column_config={"Dia de produção": st.column_config.NumberColumn(width="small")})
        st.caption("Depois do último dia, a meta passa a ser o valor final. Os dias contam "
                   "só quando há produção.")


def tela_curva_arranque(usuario: Mapping[str, Any]) -> None:
    mensagem = st.session_state.pop(_MENSAGEM, None)
    if mensagem:
        st.success(mensagem)
    try:
        lista = _em_cache(url_configurada(), versao_arranque(), usuario["email"])
    except _ERROS as erro:
        _erro("Não foi possível carregar as curvas de arranque", erro)
        return
    editar = tem_permissao(usuario, PERMISSAO_EDITAR)
    pns_ftq: list[str] = []
    if editar:
        try:
            pns_ftq = opcoes_pns(usuario["email"])
        except _ERROS as erro:
            _erro("Não foi possível listar os PNs do FTQ", erro)
    if not lista:
        st.info("Nenhum projeto com curva de arranque ainda."
                + (" Cadastre o primeiro abaixo." if editar else ""))
    else:
        por_id = {p["id"]: p for p in lista}
        coluna, _ = st.columns([2, 3])
        escolhido = coluna.selectbox(
            "Projeto", list(por_id), key="arr_projeto",
            format_func=lambda i: por_id[i]["nome"] + ("" if por_id[i]["ativo"] else " (encerrado)"))
        projeto = por_id[escolhido]
        _curva(projeto)
        if editar:
            _gestao(usuario, projeto, pns_ftq)
    if editar:
        _novo(usuario, pns_ftq, aberto=not lista)


__all__ = ["figura_curva", "ppm_br", "tela_curva_arranque"]
