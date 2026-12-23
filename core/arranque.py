"""Aba "Curva de arranque" do FTQ — ciclos A2 (cadastro e curva teórica) e
A3 (produção, FTQ real e farol) e A4 (FTQ Plan da curva da engenharia).

As contas ficam em ``core.arranque_calculo`` (exatas, em Decimal); o banco em
``database.arranque_store``. Esta tela só arredonda na exibição, como a
folha EAEW_0-3_CS_POR_00-51-F01.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
import logging
import re
from typing import Any, Callable, Mapping

import pandas as pd
import plotly.graph_objects as go
import streamlit as st
from sqlalchemy.exc import SQLAlchemyError

from core.arranque_calculo import (
    ATENDE,
    DIAS_POR_CURVA,
    FATORES,
    MELHORIA_PADRAO,
    NAO_ATENDE,
    PREVISTO,
    SEM_PRODUCAO,
    CurvaTeorica,
    DiaDefeitos,
    DiaReal,
    arredondar,
    curva_por_dias,
    curva_real,
    decimal_exato,
    ftq_plan,
    plano_diario,
)
from core.auth import TAMANHO_MINIMO_MOTIVO, tem_permissao
from core.ui_feedback import exibir_erro_operacao
from core.ui_kit import (
    AZUL, CINZA, COR_ATENCAO, COR_BOM, COR_CRITICO, COR_INFO, CONFIG_PLOTLY, OURO, colorir,
    estilizar_figura, kpis, material, recarregar, rotulo_material,
)
from database.arranque_import import TURNOS, planilha_ftq_plan, turno_do_nome
from database.arranque_store import (
    CONDICOES,
    PERMISSAO_EDITAR,
    atualizar_projeto,
    carregar_arranque,
    carregar_curva_real,
    criar_projeto,
    gravar_producao,
    lancar_producao,
    mudar_situacao,
    opcoes_pns,
    planejar_producao,
    teorica_de,
    versao_arranque,
)
from database.engine import url_configurada

logger = logging.getLogger(__name__)

_ERROS = (SQLAlchemyError, ValueError, PermissionError)
_MENSAGEM = "arr_mensagem"
_DIAS = sorted(DIAS_POR_CURVA.values(), reverse=True)
VERMELHO = "#e5484d"  # status "crítico": só para dia acima da meta, sempre com ícone e texto
_SITUACOES = {ATENDE: "Atende", NAO_ATENDE: "Acima da meta",
              SEM_PRODUCAO: "Defeitos sem produção lançada", PREVISTO: "Previsto"}
_COR_SITUACAO = {"Atende": COR_BOM, "Acima da meta": COR_CRITICO,
                 "Defeitos sem produção lançada": COR_ATENCAO, "Previsto": COR_INFO}
_MODO_DEFEITOS = "🔢 Defeitos por dia"
_MODO_PPM = "📈 PPM"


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


@st.cache_data(ttl=600, max_entries=16, show_spinner=False)
def _real_em_cache(database_url: str, versao: tuple, email: str,
                   projeto_id: int) -> dict[str, Any]:
    return carregar_curva_real(projeto_id, email)


# ---------------------------------------------------------------------------
# Figura
# ---------------------------------------------------------------------------


def figura_curva(teorica: CurvaTeorica, nome: str,
                 real: list[DiaReal] | None = None) -> go.Figure:
    produzidos = [d for d in real or () if d.dia is not None]
    ultimo = max([teorica.dias, *(d.dia for d in produzidos)])
    dias = list(range(1, ultimo + 1))
    metas = [teorica.meta_do_dia(d) for d in dias]
    valores = [float(v) for v in metas]  # float só para desenhar
    textos = [ppm_br(v) for v in metas]
    figura = go.Figure(go.Scatter(
        x=dias, y=valores, mode="lines", line=dict(color=AZUL, width=2), name="Meta (teórica)",
        showlegend=bool(produzidos), customdata=textos,
        hovertemplate="Dia %{x}: meta de %{customdata} PPM<extra></extra>",
    ))
    figura.add_scatter(
        x=[1, teorica.dias], y=[valores[0], valores[teorica.dias - 1]], mode="markers+text",
        marker=dict(color=AZUL, size=9, line=dict(color="#ffffff", width=2)),
        text=[textos[0], textos[teorica.dias - 1]], textposition=["top right", "top left"],
        showlegend=False, hoverinfo="skip", cliponaxis=False,
    )
    if produzidos:
        figura.add_scatter(
            x=[d.dia for d in produzidos], y=[float(d.ftq) for d in produzidos],
            mode="lines+markers", name="FTQ real", line=dict(color=OURO, width=2),
            marker=dict(size=9, color=[OURO if d.situacao == ATENDE else VERMELHO
                                       for d in produzidos],
                        line=dict(color="#ffffff", width=2)),
            customdata=[[f"{d.data:%d/%m}", ppm_br(d.ftq, 2), ppm_br(d.meta, 2), d.defeitos,
                         d.pecas, "atende" if d.situacao == ATENDE else "acima da meta"]
                        for d in produzidos],
            hovertemplate=("Dia %{x} (%{customdata[0]}): %{customdata[1]} PPM — "
                           "%{customdata[3]} defeito(s) em %{customdata[4]} peça(s)<br>"
                           "meta %{customdata[2]} PPM · %{customdata[5]}<extra></extra>"),
        )
    titulo = "FTQ real × curva teórica" if produzidos else "Curva teórica"
    estilizar_figura(figura, f"{titulo} — {nome} (curva {teorica.curva}, "
                             f"{teorica.dias} dias de produção)", 360)
    figura.update_xaxes(title_text="Dia de produção", dtick=5 if ultimo > 10 else 1,
                        range=[0.5, ultimo + 0.5], showgrid=False)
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
    with st.expander("Novo projeto", expanded=aberto, icon=material("add_circle")):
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
        with st.expander("Corrigir projeto", icon=material("edit")):
            dados, teorica = _formulario(f"arr_ed_{versao}", projeto, pns_ftq)
            motivo = st.text_input("Motivo da correção (obrigatório)", key=f"arr_ed_mot_{versao}")
            if st.button("Salvar correção", key=f"arr_ed_btn_{projeto['id']}",
                         disabled=teorica is None or not dados["pns"] or not _motivo_ok(motivo)):
                _executar(lambda: atualizar_projeto(projeto["id"], dados, email, motivo=motivo),
                          "Projeto corrigido.", "Não foi possível corrigir o projeto")
    rotulo = "⏸ Encerrar projeto" if projeto["ativo"] else "▶ Reabrir projeto"
    with st.expander(rotulo[2:], icon=material("pause" if projeto["ativo"] else "play_arrow")):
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


def _curva(usuario: Mapping[str, Any], projeto: Mapping[str, Any]) -> dict[str, Any] | None:
    try:
        teorica = teorica_de(projeto)
    except ValueError as erro:
        _erro("O projeto tem dados inválidos", erro)
        return None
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
    dados, real, dias = None, [], []
    try:
        dados = _real_em_cache(url_configurada(), versao_arranque(), usuario["email"],
                               projeto["id"])
        real = curva_real(teorica, projeto["data_inicio"], dados["pecas"], dados["defeitos"])
        dias = plano_diario(teorica, projeto["data_inicio"], dados["pecas_turno"],
                            dados["planejado"], dados["defeitos"])
    except _ERROS as erro:
        _erro("Não foi possível calcular o FTQ real", erro)
    modo = _MODO_PPM
    if any(d.permitidos is not None for d in dias):
        modo = st.segmented_control(
            "Ver a curva em", [_MODO_DEFEITOS, _MODO_PPM], default=_MODO_DEFEITOS,
            key=f"arr_modo_{projeto['id']}", format_func=rotulo_material,
            help="Defeitos permitidos = meta do dia (PPM) × peças ÷ 1.000.000. O PPM é a "
                 "unidade do documento EAEW_0-3_CS_POR_00-51.") or _MODO_DEFEITOS
    if modo == _MODO_DEFEITOS:
        _visao_defeitos(projeto, dias, dados)
    else:
        _resumo_real(teorica, real, dados)
        st.plotly_chart(figura_curva(teorica, projeto["nome"], real), width="stretch",
                        config=CONFIG_PLOTLY, key=f"arr_fig_{projeto['id']}")
        if real:
            _farol(real)
        if not dias:
            st.caption("Importe o relatório da engenharia para ver também os defeitos "
                       "permitidos por dia (em quantidade).")
    with st.expander(f"Meta de cada dia de produção ({teorica.dias} dias)",
                     icon=material("assignment")):
        st.dataframe(
            {"Dia de produção": list(range(1, teorica.dias + 1)),
             "Meta (PPM)": [ppm_br(v) for v in teorica.valores]},
            hide_index=True, width=360, height=min(38 + 35 * teorica.dias, 460),
            column_config={"Dia de produção": st.column_config.NumberColumn(width="small")})
        st.caption("Depois do último dia, a meta passa a ser o valor final. Os dias contam "
                   "só quando há produção.")
    return dados


def figura_defeitos(dias: list[DiaDefeitos], nome: str) -> go.Figure:
    rotulos = [f"{d.data:%d/%m}" for d in dias]
    realizados = [d for d in dias if d.realizado or d.situacao == SEM_PRODUCAO]
    cor = {ATENDE: OURO, NAO_ATENDE: VERMELHO, SEM_PRODUCAO: CINZA}
    figura = go.Figure(go.Bar(
        x=[f"{d.data:%d/%m}" for d in realizados], y=[d.defeitos for d in realizados],
        name="Defeitos ocorridos", marker_color=[cor[d.situacao] for d in realizados],
        customdata=[[_SITUACOES[d.situacao], "—" if d.permitidos is None
                     else ppm_br(d.permitidos, 2)] for d in realizados],
        hovertemplate="%{x}: %{y} defeito(s) · permitidos %{customdata[1]}<br>"
                      "%{customdata[0]}<extra></extra>",
    ))
    figura.add_scatter(
        x=rotulos, y=[None if d.permitidos is None else float(d.permitidos) for d in dias],
        mode="lines+markers", name="Defeitos permitidos", line=dict(color=AZUL, width=2),
        marker=dict(size=6), connectgaps=False,
        customdata=[["—" if d.permitidos is None else ppm_br(d.permitidos, 2),
                     "—" if d.dia is None else d.dia,
                     "real" if d.realizado else "planejada"] for d in dias],
        hovertemplate="%{x} (dia %{customdata[1]}): %{customdata[0]} permitido(s) "
                      "— produção %{customdata[2]}<extra></extra>",
    )
    estilizar_figura(figura, f"Defeitos por dia — {nome}", 360)
    figura.update_xaxes(type="category", categoryorder="array", categoryarray=rotulos,
                        title_text="Data de produção", showgrid=False,
                        nticks=min(len(rotulos), 20))
    figura.update_yaxes(title_text="Defeitos", rangemode="tozero")
    figura.update_layout(separators=",.")
    return figura


def _referencia(dias: list[DiaDefeitos]) -> DiaDefeitos | None:
    """Hoje; senão o próximo dia previsto; senão o último realizado."""
    hoje = date.today()
    for d in dias:
        if d.data == hoje and d.permitidos is not None:
            return d
    futuros = [d for d in dias if d.data > hoje and d.permitidos is not None]
    if futuros:
        return futuros[0]
    feitos = [d for d in dias if d.realizado and d.dia is not None]
    return feitos[-1] if feitos else None


def _turnos_br(valores: Mapping[str, Decimal | None]) -> str:
    return " · ".join(f"{t} {'—' if v is None else ppm_br(v, 2)}" for t, v in valores.items())


def _visao_defeitos(projeto: Mapping[str, Any], dias: list[DiaDefeitos], dados) -> None:
    feitos = [d for d in dias if d.realizado and d.dia is not None]
    sem_producao = [d for d in dias if d.situacao == SEM_PRODUCAO]
    if sem_producao:
        datas = ", ".join(f"{d.data:%d/%m}" for d in sem_producao[:8])
        st.warning(f"{len(sem_producao)} dia(s) com defeitos no FTQ e sem produção real "
                   f"lançada ({datas}{' …' if len(sem_producao) > 8 else ''}).",
                   icon=material("warning"))
    if feitos and feitos[-1].situacao == NAO_ATENDE:
        ultimo = feitos[-1]
        st.error(f"Curva da qualidade não atendida em {ultimo.data:%d/%m/%Y} (dia {ultimo.dia}): "
                 f"{ultimo.defeitos} defeito(s) para {ppm_br(ultimo.permitidos, 2)} permitido(s). "
                 "Pela EAEW_0-3_CS_POR_00-51, a curva de arranque da engenharia não deve avançar.",
                 icon=material("error"))
    ref = _referencia(dias)
    atendidos = sum(d.situacao == ATENDE for d in feitos)
    itens = []
    if ref is not None:
        quando = "hoje" if ref.data == date.today() else f"em {ref.data:%d/%m}"
        itens.append({"icone": "🎯", "rotulo": f"Permitidos {quando}",
                      "valor": ppm_br(ref.permitidos, 2),
                      "contexto": f"dia {ref.dia} · " + _turnos_br(ref.permitidos_turno)})
        if ref.realizado:
            itens.append({"icone": "🔎", "rotulo": f"Ocorridos {quando}", "valor": ref.defeitos,
                          "tom": "bom" if ref.situacao == ATENDE else "alerta",
                          "contexto": f"em {ref.pecas_reais:,} peça(s)".replace(",", ".")})
    if feitos:
        itens.append({"icone": "🚦", "rotulo": "Dias dentro da meta",
                      "valor": f"{atendidos} de {len(feitos)}",
                      "progresso": atendidos / len(feitos),
                      "tom": "bom" if atendidos == len(feitos) else "alerta",
                      "contexto": "todos atendidos" if atendidos == len(feitos)
                      else f"{len(feitos) - atendidos} dia(s) acima do permitido"})
        permitido_total = sum((d.permitidos for d in feitos), Decimal(0))
        itens.append({"icone": "🧮", "rotulo": "Defeitos no arranque",
                      "valor": sum(d.defeitos for d in feitos),
                      "contexto": f"para {ppm_br(permitido_total, 2)} permitidos até aqui"})
    else:
        previstos = [d for d in dias if d.permitidos is not None]
        itens.append({"icone": "🗓️", "rotulo": "Dias previstos", "valor": len(previstos),
                      "contexto": "ainda sem produção real lançada"})
    kpis(itens)
    st.plotly_chart(figura_defeitos(dias, projeto["nome"]), width="stretch",
                    config=CONFIG_PLOTLY, key=f"arr_fig_def_{projeto['id']}")
    turnos = sorted({t for d in dias for t in d.permitidos_turno})
    with st.expander("Defeitos permitidos e farol dia a dia", expanded=True,
                     icon=material("traffic")):
        tabela = {
            "Data": [f"{d.data:%d/%m/%Y}" for d in dias],
            "Dia": ["—" if d.dia is None else str(d.dia) for d in dias],
            "Peças": [f"{d.pecas_reais:,}".replace(",", ".") if d.realizado
                      else ("—" if d.planejado is None else f"{fator_br(d.planejado)} (plan.)")
                      for d in dias],
        }
        for turno in turnos:
            tabela[f"Permitidos {turno}"] = [
                "—" if d.permitidos_turno.get(turno) is None
                else ppm_br(d.permitidos_turno[turno], 2) for d in dias]
        tabela["Permitidos no dia"] = ["—" if d.permitidos is None else ppm_br(d.permitidos, 2)
                                       for d in dias]
        tabela["Defeitos"] = [d.defeitos if d.realizado or d.defeitos else "—" for d in dias]
        tabela["Situação"] = [_SITUACOES[d.situacao] for d in dias]
        tabela["Defeitos"] = [str(v) for v in tabela["Defeitos"]]
        st.dataframe(colorir(pd.DataFrame(tabela), {"Situação": _COR_SITUACAO}),
                     hide_index=True, width="stretch",
                     height=min(38 + 35 * len(dias), 420),
                     column_config={"Dia": st.column_config.TextColumn(width=45),
                                    "Defeitos": st.column_config.TextColumn(width=70),
                                    "Situação": st.column_config.TextColumn(width=175)})
        st.caption("Permitidos = meta do dia (PPM) × peças ÷ 1.000.000, por turno. Dias já "
                   "produzidos usam as peças reais; os próximos, a produção planejada do "
                   "relatório da engenharia. O farol compara o valor exato (sem arredondar): "
                   "33,53 permitidos aceitam até 33 defeitos.")
    if (dados or {}).get("locais"):
        st.caption("Defeitos por local de detecção: " + " · ".join(
            f"{local} {total}" for local, total in
            sorted(dados["locais"].items(), key=lambda i: -i[1])))


def _resumo_real(teorica: CurvaTeorica, real: list[DiaReal], dados) -> None:
    produzidos = [d for d in real if d.dia is not None]
    sem_producao = [d for d in real if d.situacao == SEM_PRODUCAO]
    if sem_producao:
        datas = ", ".join(f"{d.data:%d/%m}" for d in sem_producao[:8])
        st.warning(f"{len(sem_producao)} dia(s) com defeitos no FTQ e sem produção lançada "
                   f"({datas}{' …' if len(sem_producao) > 8 else ''}). Importe o relatório "
                   "da engenharia ou lance a produção desses dias.", icon=material("warning"))
    if not produzidos:
        st.info("Ainda sem produção lançada: importe o relatório da engenharia (ou lance à mão) "
                "para ver o FTQ real contra a curva.")
        return
    ultimo = produzidos[-1]
    if ultimo.situacao == NAO_ATENDE:
        st.error(f"Curva da qualidade não atendida no dia {ultimo.dia} "
                 f"({ultimo.data:%d/%m/%Y}): FTQ de {ppm_br(ultimo.ftq, 2)} PPM para meta de "
                 f"{ppm_br(ultimo.meta, 2)} PPM. Pela EAEW_0-3_CS_POR_00-51, a curva de arranque "
                 "da engenharia não deve avançar.", icon=material("error"))
    atendidos = sum(d.situacao == ATENDE for d in produzidos)
    defeitos = sum(d.defeitos for d in produzidos)
    pecas = sum(d.pecas for d in produzidos)
    locais = (dados or {}).get("locais") or {}
    kpis([
        {"icone": "🏭", "rotulo": "Dias com produção", "valor": len(produzidos),
         "contexto": f"de {teorica.dias} da curva" if len(produzidos) <= teorica.dias
         else f"curva de {teorica.dias} dias concluída"},
        {"icone": "🚦", "rotulo": "Dentro da meta", "valor": f"{atendidos} de {len(produzidos)}",
         "progresso": atendidos / len(produzidos),
         "tom": "bom" if atendidos == len(produzidos) else "alerta",
         "contexto": "todos os dias atendidos" if atendidos == len(produzidos)
         else f"{len(produzidos) - atendidos} dia(s) acima da meta"},
        {"icone": "📉", "rotulo": f"FTQ do dia {ultimo.dia}",
         "valor": f"{ppm_br(ultimo.ftq)} PPM", "tom": "bom" if ultimo.situacao == ATENDE else "alerta",
         "contexto": f"meta {ppm_br(ultimo.meta)} PPM em {ultimo.data:%d/%m}"},
        {"icone": "🔎", "rotulo": "Defeitos", "valor": defeitos,
         "contexto": f"em {pecas:,} peça(s)".replace(",", ".")},
    ])
    if locais:
        st.caption("Defeitos por local de detecção: " + " · ".join(
            f"{local} {total}" for local, total in sorted(locais.items(), key=lambda i: -i[1])))


def _farol(real: list[DiaReal]) -> None:
    with st.expander("Farol dia a dia", expanded=True, icon=material("traffic")):
        linhas = sorted(real, key=lambda d: d.data, reverse=True)
        st.dataframe(colorir(pd.DataFrame(
            {"Data": [f"{d.data:%d/%m/%Y}" for d in linhas],
             "Dia": ["—" if d.dia is None else str(d.dia) for d in linhas],
             "Peças": [f"{d.pecas:,}".replace(",", ".") for d in linhas],
             "Defeitos": [d.defeitos for d in linhas],
             "FTQ real (PPM)": ["—" if d.ftq is None else ppm_br(d.ftq, 2) for d in linhas],
             "Meta (PPM)": ["—" if d.meta is None else ppm_br(d.meta, 2) for d in linhas],
             "Situação": [_SITUACOES[d.situacao] for d in linhas]}),
            {"Situação": _COR_SITUACAO}),
            hide_index=True, width="stretch", height=min(38 + 35 * len(linhas), 420),
            column_config={"Dia": st.column_config.TextColumn(width=50),
                           "Defeitos": st.column_config.NumberColumn(width=80)})
        st.caption("FTQ = defeitos (todos os turnos e locais, inclusive GATE) × 1.000.000 ÷ "
                   "peças produzidas (soma dos turnos). Atende quando o FTQ fica igual ou abaixo "
                   "da meta do dia; a comparação é feita sem arredondar.")


def _importar(usuario: Mapping[str, Any], projeto: Mapping[str, Any], dados) -> None:
    email, n = usuario["email"], st.session_state.get("arr_form_n", 0)
    with st.expander("Relatório da engenharia (produção real e FTQ Plan)",
                     icon=material("upload_file")):
        arquivo = st.file_uploader(
            "Relatório de curva da engenharia (.xlsm ou .xlsx)", type=["xlsm", "xlsx"],
            key=f"arr_up_{projeto['id']}_{n}",
            help='Um arquivo por turno; vale a coluna "Real production". A produção do dia '
                 "é a soma dos turnos. O relatório substitui o que foi lançado à mão.")
        if arquivo is None:
            return
        sugerido = turno_do_nome(arquivo.name)
        turno = st.selectbox("Turno do relatório *", TURNOS,
                             index=TURNOS.index(sugerido) if sugerido else None,
                             key=f"arr_up_turno_{projeto['id']}_{n}", placeholder="Selecione",
                             help="Sugerido pelo nome do arquivo (ex.: “2º T”).")
        if turno is None:
            return
        try:
            plano = planejar_producao(projeto["id"], arquivo.getvalue(), arquivo.name, turno,
                                      email)
        except _ERROS as erro:
            _erro("Não foi possível ler o relatório", erro)
            return
        partes = [f"{len(plano.novos)} dia(s) novo(s)", f"{len(plano.alterados)} alterado(s)",
                  f"{plano.iguais} sem mudança"]
        if plano.sem_valor:
            partes.append(f"{plano.sem_valor} dia(s) ainda sem produção real no relatório")
        if plano.antes_do_inicio:
            partes.append(f"{plano.antes_do_inicio} antes do início do projeto (ignorados)")
        if plano.planejado_mudou:
            partes.append(f"{plano.planejado_mudou} dia(s) de produção planejada novos ou "
                          "alterados")
        st.caption(f"{turno} turno: " + " · ".join(partes) + ".")
        if plano.alterados:
            st.dataframe(
                {"Data": [f"{d:%d/%m/%Y}" for d, *_ in plano.alterados],
                 "Antes": [f"{a} ({o.lower()})" for _, a, _, o in plano.alterados],
                 "Relatório": [novo for _, _, novo, _ in plano.alterados]},
                hide_index=True, width=420)
        if st.button("Gravar produção", type="primary", key=f"arr_up_btn_{projeto['id']}",
                     disabled=not plano.tem_mudanca):
            _executar(lambda: gravar_producao(plano, email),
                      f"Produção do {turno} turno gravada ({arquivo.name}).",
                      "Não foi possível gravar a produção")
        _ftq_plan(projeto, plano, dados, arquivo.name)


def _ftq_plan(projeto: Mapping[str, Any], plano, dados, arquivo: str) -> None:
    """FTQ Plan da curva da engenharia (coluna M) para o turno do relatório."""
    st.markdown(f"**:material/send: FTQ Plan para a engenharia — coluna M, {plano.turno} turno**")
    if not plano.planejado:
        st.caption('O relatório não tem a coluna "Planned production"; sem ela não há FTQ Plan.')
        return
    teorica, dados = teorica_de(projeto), dados or {}
    # numeração única dos dias da curva: todos os turnos, com este arquivo no lugar
    # do planejado já gravado para o turno dele
    planejado = {d: dict(t) for d, t in (dados.get("planejado") or {}).items()}
    for data, valor in plano.planejado.items():
        planejado.setdefault(data, {})[plano.turno] = valor
    dias = {d.data: d.dia for d in plano_diario(
        teorica, projeto["data_inicio"], dados.get("pecas_turno") or {}, planejado, {})}
    linhas = ftq_plan(teorica, projeto["data_inicio"], dados.get("pecas") or {},
                      plano.planejado, dias)
    invalidos = sum(item.planejado is None for item in linhas)
    st.dataframe(
        {"Data": [f"{i.data:%d/%m/%Y}" for i in linhas],
         "Dia da curva": ["—" if i.dia is None else str(i.dia) for i in linhas],
         "Produção planejada": ["—" if i.planejado is None else fator_br(i.planejado)
                                for i in linhas],
         "Meta (PPM)": ["—" if i.meta is None else ppm_br(i.meta, 2) for i in linhas],
         "FTQ Plan (defeitos)": ["—" if i.ftq_plan is None else ppm_br(i.ftq_plan, 2)
                                 for i in linhas]},
        hide_index=True, width="stretch", height=min(38 + 35 * len(linhas), 320))
    st.caption(
        "FTQ Plan = meta do dia (PPM) × produção planejada do turno ÷ 1.000.000. O dia da curva "
        "segue a produção real já gravada (todos os turnos) e, depois dela, os dias planejados."
        + (f" {invalidos} dia(s) com produção planejada inválida no relatório (ex.: #REF!) "
           "ficaram sem FTQ Plan." if invalidos else ""))
    nome = re.sub(r"[^\w\- ]+", "", projeto["nome"]).strip() or "projeto"
    st.download_button(
        "FTQ Plan em Excel", planilha_ftq_plan(linhas, plano.turno, projeto["nome"]),
        icon=material("download"),
        file_name=f"FTQ Plan {nome} {plano.turno} turno.xlsx",
        mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        key=f"arr_plan_down_{projeto['id']}",
        help=f"Para colar na coluna M de {arquivo} (a planilha da engenharia não é alterada).")


def _manual(usuario: Mapping[str, Any], projeto: Mapping[str, Any], dados) -> None:
    email, n = usuario["email"], st.session_state.get("arr_form_n", 0)
    hoje, inicio = date.today(), projeto["data_inicio"]
    with st.expander("Lançar produção à mão", icon=material("edit_note")):
        if inicio > hoje:
            st.info(f"O projeto começa em {inicio:%d/%m/%Y}; os lançamentos valem a partir daí.")
            return
        c1, c2, c3 = st.columns(3)
        quando = c1.date_input("Data *", value=hoje, min_value=inicio, max_value=hoje,
                               format="DD/MM/YYYY", key=f"arr_man_data_{projeto['id']}_{n}")
        turno = c2.selectbox("Turno *", TURNOS, key=f"arr_man_turno_{projeto['id']}_{n}")
        pecas = c3.number_input("Peças produzidas *", min_value=0, step=1, value=None,
                                key=f"arr_man_pecas_{projeto['id']}_{n}")
        atual = None
        if dados is not None and not dados["producao"].empty:
            tabela = dados["producao"]
            achado = tabela[(tabela["Data"] == quando) & (tabela["Turno"] == turno)]
            if not achado.empty:
                atual = achado.iloc[0]
        motivo = ""
        if atual is not None:
            st.caption(f"Já lançado para {quando:%d/%m/%Y} ({turno} turno): {atual['Peças']} "
                       f"peça(s), origem {atual['Origem'].lower()}. Trocar exige motivo.")
            motivo = st.text_input("Motivo (obrigatório)", key=f"arr_man_mot_{projeto['id']}_{n}")
        if st.button("Lançar produção", key=f"arr_man_btn_{projeto['id']}",
                     disabled=pecas is None or (atual is not None and not _motivo_ok(motivo))):
            _executar(lambda: lancar_producao(projeto["id"], quando, turno, int(pecas), email,
                                              motivo=motivo),
                      f"Produção de {quando:%d/%m/%Y} ({turno} turno) lançada.",
                      "Não foi possível lançar a produção")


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
        dados = _curva(usuario, projeto)
        if editar:
            if projeto["ativo"]:
                _importar(usuario, projeto, dados)
                _manual(usuario, projeto, dados)
            _gestao(usuario, projeto, pns_ftq)
    if editar:
        _novo(usuario, pns_ftq, aberto=not lista)


__all__ = ["figura_curva", "ppm_br", "tela_curva_arranque"]
