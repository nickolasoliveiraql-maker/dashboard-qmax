"""Tela dos Custos da não Qualidade — ciclos C2 e C3.

Visão geral (quanto, de quem e por quê), Lançamentos (cadastro, edição e
revisão) e DPE (etapas da nota de terceiros). As regras e as permissões ficam
em ``database.cnq_store``; aqui só se esconde o que o perfil não pode fazer.
"""

from __future__ import annotations

from datetime import date
import hashlib
from html import escape
import logging
from typing import Any, Callable, Iterable, Mapping

import pandas as pd
import plotly.graph_objects as go
import streamlit as st
from sqlalchemy.exc import SQLAlchemyError

from config.settings import MAX_SPREADSHEET_FILE_MB
from core.auth import tem_permissao
from core.custos_formulario import gerar_formulario
from core.text_utils import normalizar_codigo
from core.ui_feedback import confirmar_acao_sensivel, exibir_erro_operacao
from core.ui_kit import (
    AQUA,
    AZUL,
    COR_ATENCAO,
    COR_BOM,
    COR_NEUTRO,
    CONFIG_PLOTLY,
    LARANJA,
    SUPERFICIE,
    TINTA_2,
    area_secao,
    barra_abas,
    estilizar_figura,
    icone_html,
    kpis,
    material,
    recarregar,
    rotulo_material,
)
from database.cnq_import import (
    PERMISSAO_IMPORTAR,
    ano_do_arquivo,
    executar_importacao,
    planejar_importacao,
)
from database.cnq_store import (
    CONTA_PADRAO,
    ENT_PADRAO,
    ETAPAS_DPE,
    MESES,
    PERMISSAO_EDITAR,
    PERMISSAO_VER,
    SUB_CONTA_PADRAO,
    TIPO_CHARGEBACK,
    TIPO_CONTENCAO,
    TIPO_GARANTIA,
    TIPOS_CUSTO,
    atualizar_lancamento,
    cancelar_lancamento,
    concluir_revisao,
    criar_lancamento,
    desfazer_ultima_etapa,
    encerrar_dpes,
    listar_lancamentos,
    opcoes_lancamento,
    reabrir_dpe,
    registrar_etapa,
    versao_custos,
)
from database.engine import url_configurada


logger = logging.getLogger(__name__)

PAINEL_CUSTOS = "Custos da não Qualidade"
SECAO_VISAO = "📊 Visão geral"
SECAO_LANCAMENTOS = "📋 Lançamentos"
SECAO_DPE = "🧾 DPE"
SECAO_IMPORTAR = "📥 Importar planilha"

TODOS = "Todos"
NOMES_TIPO = {
    TIPO_CONTENCAO: "Contenção externa",
    TIPO_CHARGEBACK: "Chargeback do cliente",
    TIPO_GARANTIA: "Garantia",
}
# A cor acompanha o tipo, mesmo com filtro.
CORES_TIPO = {TIPO_CONTENCAO: AZUL, TIPO_CHARGEBACK: LARANJA, TIPO_GARANTIA: AQUA}
PROPRIO_CLIENTE = 0  # opção "débito do cliente" na lista de empresas

FILTRO_ATIVOS, FILTRO_REVISAR, FILTRO_CANCELADOS = "Ativos", "A revisar", "Cancelados"
DPE_ABERTAS, DPE_CONCLUIDAS = "Em andamento", "Concluídas"
_COR_SITUACAO = {"Lançado": COR_BOM, "A revisar": COR_ATENCAO, "Cancelado": COR_NEUTRO}

_ERROS = (SQLAlchemyError, ValueError, PermissionError)
_MENSAGEM, _CONTADOR_NOVO = "cnq_mensagem", "cnq_novo_numero"


# ---------------------------------------------------------------------------
# Apresentação (funções puras)
# ---------------------------------------------------------------------------


def reais(valor: float) -> str:
    return "R$ " + f"{valor:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def reais_curto(valor: float) -> str:
    """298742.87 → "299 mil"; 38689.73 → "38,7 mil"; 812 → "812"."""
    if round(valor) < 1000:
        return f"{valor:.0f}"
    if valor < 99_950:
        return f"{valor / 1000:.1f} mil".replace(".", ",")
    if valor < 999_500:
        return f"{valor / 1000:.0f} mil"
    return f"{valor / 1_000_000:.2f} mi".replace(".", ",")


def periodo_br(linha: Mapping[str, Any]) -> str:
    return f"{MESES[linha['mes'] - 1][:3].capitalize()}/{linha['ano']}"


def filtrar(
    linhas: Iterable[Mapping[str, Any]], *, ano: int | None = None, cliente: str = TODOS,
    tipo: str = TODOS, busca: str = "",
) -> list[Mapping[str, Any]]:
    termo = " ".join(busca.split()).casefold()
    codigo = normalizar_codigo(termo)

    def achou(linha: Mapping[str, Any]) -> bool:
        if not termo:
            return True
        texto = " ".join(str(linha[c] or "") for c in (
            "descricao", "referencia", "observacao", "empresa", "cliente", "numero_cn"))
        # "KPM11003450" encontra "KPM 11003450".
        return termo in texto.casefold() or bool(codigo) and codigo in normalizar_codigo(texto)

    return [
        linha for linha in linhas
        if (ano is None or linha["ano"] == ano) and cliente in (TODOS, linha["cliente"])
        and tipo in (TODOS, linha["tipo"]) and achou(linha)
    ]


def ocorrencias(linhas: Iterable[Mapping[str, Any]], limite: int = 10) -> pd.DataFrame:
    """As ocorrências mais caras. Lançamentos com o mesmo KPM/nota do cliente
    contam juntos (ex.: a contenção e depois o chargeback da mesma falha)."""
    grupos: dict[tuple, list[Mapping[str, Any]]] = {}
    for linha in linhas:
        chave = ((linha["cliente"], normalizar_codigo(linha["referencia"]))
                 if linha["referencia"] else ("#", linha["id"]))
        grupos.setdefault(chave, []).append(linha)
    tabela = pd.DataFrame([{
        "Ocorrência": max(g, key=lambda x: x["valor"])["descricao"],
        "Cliente": g[0]["cliente"], "KPM / nota": g[0]["referencia"],
        "Custo com": " + ".join(dict.fromkeys(NOMES_TIPO[x["tipo"]] for x in g)),
        "Lançamentos": len(g), "Total": round(sum(x["valor"] for x in g), 2),
    } for g in grupos.values()], columns=[
        "Ocorrência", "Cliente", "KPM / nota", "Custo com", "Lançamentos", "Total"])
    return tabela.sort_values("Total", ascending=False, kind="stable").head(limite)


def dias_parado(linha: Mapping[str, Any], hoje: date) -> int:
    """Dias desde a última etapa; sem nenhuma, desde o fim do mês do serviço."""
    if linha["etapas"]:
        referencia = linha["etapas"][max(linha["etapas"])]["data"]
    else:
        ano, mes = linha["ano"], linha["mes"]
        referencia = date(ano + mes // 12, mes % 12 + 1, 1)
    return max(0, (hoje - referencia).days)


def tabela_lancamentos(linhas: Iterable[Mapping[str, Any]]) -> pd.DataFrame:
    colunas = ["Nº", "Período", "Cliente", "Custo com", "Empresa", "Valor", "Descrição",
               "KPM / nota", "Contrato", "DPE", "Situação"]
    return pd.DataFrame([{
        "Nº": x["id"], "Período": periodo_br(x), "Cliente": x["cliente"],
        "Custo com": NOMES_TIPO[x["tipo"]], "Empresa": x["empresa"], "Valor": x["valor"],
        "Descrição": x["descricao"], "KPM / nota": x["referencia"],
        "Contrato": "SIM" if x["contrato"] else "NÃO",
        "DPE": ("—" if not x["terceiro_id"] else "Encerrada" if x["dpe_encerrada"]
                else f"{len(x['etapas'])} de {len(ETAPAS_DPE)}"),
        "Situação": ("Cancelado" if not x["ativo"]
                     else "A revisar" if x["pendencia"] else "Lançado"),
    } for x in linhas], columns=colunas)


def tabela_exportacao(linhas: Iterable[Mapping[str, Any]]) -> pd.DataFrame:
    linhas = list(linhas)
    extras = pd.DataFrame([{
        "Ent": x["ent"], "Conta": x["conta"], "Sub Conta": x["sub_conta"],
        "C. Custo": x["centro_custo"], "REF": x["ref"], "CN": x["numero_cn"] or "",
        "Observações": x["observacao"],
    } for x in linhas], columns=["Ent", "Conta", "Sub Conta", "C. Custo", "REF", "CN",
                                 "Observações"])
    tabela = tabela_lancamentos(linhas)
    tabela["Valor"] = [f"{v:.2f}".replace(".", ",") for v in tabela["Valor"]]
    return pd.concat([tabela, extras], axis=1)


def figura_mensal(linhas: list[Mapping[str, Any]], ano: int) -> go.Figure:
    dados = pd.DataFrame(linhas)
    eixo = [mes[:3].capitalize() for mes in MESES]
    figura = go.Figure()
    for tipo in TIPOS_CUSTO:
        parte = dados[dados["tipo"] == tipo]
        if parte.empty:
            continue
        valores = parte.groupby("mes")["valor"].sum().reindex(range(1, 13), fill_value=0.0)
        figura.add_bar(
            x=eixo, y=valores.tolist(), name=NOMES_TIPO[tipo], marker_color=CORES_TIPO[tipo],
            marker_line=dict(color=SUPERFICIE, width=2),
            customdata=[reais(v) for v in valores],
            hovertemplate=f"{NOMES_TIPO[tipo]}: %{{customdata}}<extra></extra>")
    total = dados.groupby("mes")["valor"].sum()
    for mes, valor in total.items():
        figura.add_annotation(x=eixo[mes - 1], y=valor, yshift=11, showarrow=False,
                              text=reais_curto(valor), font=dict(size=12, color=TINTA_2))
    estilizar_figura(figura, f"Custo por mês do serviço em {ano} (R$)", 330, barmode="stack",
                     hovermode="x unified", showlegend=True)
    figura.update_layout(legend_traceorder="normal")
    figura.update_xaxes(categoryorder="array", categoryarray=eixo, range=[-0.5, 11.5])
    _eixo_em_mil(figura.update_yaxes, total.max())
    return figura


def _eixo_em_mil(atualizar: Callable[..., Any], maximo: float, folga: float = 1.12) -> None:
    passo = next((p for p in (1_000, 2_000, 5_000, 10_000, 20_000, 50_000, 100_000, 200_000,
                              500_000, 1_000_000) if maximo / p <= 5), maximo / 5)
    marcas = [i * passo for i in range(int(maximo * folga // passo) + 1)]
    atualizar(range=[0, maximo * folga], tickvals=marcas,
              ticktext=["0", *(reais_curto(m).replace(",0", "") for m in marcas[1:])])


def _figura_barras(titulo: str, series: list[tuple[str, str, pd.Series]]) -> go.Figure:
    """Barras horizontais empilhadas; cada série traz valores por categoria."""
    total = sum((s for _, _, s in series[1:]), series[0][2]).sort_values()
    figura = go.Figure()
    for nome, cor, valores in series:
        valores = valores.reindex(total.index)
        figura.add_bar(
            y=[escape(str(i)) for i in total.index], x=valores.tolist(), orientation="h",
            name=nome, marker_color=cor, marker_line=dict(color=SUPERFICIE, width=2),
            customdata=[reais(v) for v in valores],
            hovertemplate=f"%{{y}} · {nome}: %{{customdata}}<extra></extra>")
    soma = total.sum()
    for categoria, valor in total.items():
        figura.add_annotation(
            y=escape(str(categoria)), x=valor, xanchor="left", xshift=6, showarrow=False,
            text=f"{reais_curto(valor)} · {valor / soma:.0%}", font=dict(size=12, color=TINTA_2))
    # As cores são as da legenda do gráfico mensal, logo acima.
    estilizar_figura(figura, titulo, 250, barmode="stack", showlegend=False)
    figura.update_yaxes(showgrid=False)
    _eixo_em_mil(figura.update_xaxes, total.max(), 1.35)
    return figura


def figura_clientes(linhas: list[Mapping[str, Any]]) -> go.Figure:
    dados = pd.DataFrame(linhas)
    clientes = dados["cliente"].unique()
    series = [
        (NOMES_TIPO[tipo], CORES_TIPO[tipo],
         dados[dados["tipo"] == tipo].groupby("cliente")["valor"].sum()
         .reindex(clientes, fill_value=0.0))
        for tipo in TIPOS_CUSTO if (dados["tipo"] == tipo).any()
    ]
    return _figura_barras("Por cliente e tipo de custo (R$)", series)


def figura_empresas(linhas: list[Mapping[str, Any]]) -> go.Figure:
    dados = pd.DataFrame(linhas)
    valores = (dados.assign(empresa=dados["empresa"].replace("CLIENTE", "Próprio cliente"))
               .groupby("empresa")["valor"].sum())
    return _figura_barras("Contenção externa: quem executou (R$)",
                          [("Contenção externa", CORES_TIPO[TIPO_CONTENCAO], valores)])


# ---------------------------------------------------------------------------
# Dados e gravação
# ---------------------------------------------------------------------------


@st.cache_data(show_spinner=False, max_entries=16)
def _lancamentos_em_cache(url: str, versao: tuple, email: str) -> list[dict[str, Any]]:
    # url e versao só entram na chave: mudam com o banco e a cada gravação.
    return listar_lancamentos(email, incluir_cancelados=True)


@st.cache_data(show_spinner=False, max_entries=16, ttl=60)
def _opcoes_em_cache(url: str, versao: tuple, email: str) -> dict[str, Any]:
    return opcoes_lancamento(email)


def _executar(operacao: Callable[[], Any], mensagem) -> None:
    """Grava, guarda a confirmação e recarrega; erro aparece no lugar."""
    try:
        resultado = operacao()
    except _ERROS as erro:
        exibir_erro_operacao(logger, "Falha ao gravar custo da não qualidade.",
                             "Não foi possível salvar", erro)
        return
    st.session_state[_MENSAGEM] = mensagem(resultado) if callable(mensagem) else mensagem
    recarregar()


def _selecionada(linhas: list, tabela: pd.DataFrame, chave: str, config: dict) -> Any:
    """Tabela com seleção de uma linha. A chave muda com as linhas exibidas:
    a seleção nunca "escorrega" para outro lançamento ao trocar o filtro."""
    assinatura = hashlib.sha1(",".join(str(x["id"]) for x in linhas).encode()).hexdigest()[:12]
    estilo = _com_centavos(tabela, "Valor")
    if "Situação" in tabela.columns:
        estilo = estilo.map(lambda v: (f"color: {_COR_SITUACAO[v]}; font-weight: 600"
                                       if v in _COR_SITUACAO else ""), subset=["Situação"])
    evento = st.dataframe(estilo, hide_index=True, width="stretch", on_select="rerun",
                          selection_mode="single-row", key=f"{chave}_{assinatura}",
                          column_config=config)
    escolhidas = evento.selection.rows if evento is not None else []
    return linhas[escolhidas[0]] if escolhidas and escolhidas[0] < len(linhas) else None


def _com_centavos(tabela: pd.DataFrame, coluna: str):
    """Mostra 1.787,50 sem virar texto: a ordenação continua numérica."""
    return tabela.style.format({coluna: lambda v: reais(v)[3:]})


# ---------------------------------------------------------------------------
# Visão geral
# ---------------------------------------------------------------------------


def _indicadores(linhas: list[Mapping[str, Any]], abertas: list, hoje: date) -> None:
    total = sum(x["valor"] for x in linhas)
    por_mes = pd.DataFrame(linhas).groupby("mes")["valor"].sum()
    ultimo = int(por_mes.index.max())
    anterior = por_mes.get(ultimo - 1)
    contexto_mes, tom = "sem mês anterior para comparar", None
    if (linhas[0]["ano"], ultimo) == (hoje.year, hoje.month):
        # Mês pela metade não se compara com um mês fechado.
        contexto_mes = "mês em andamento" + (
            f" · {MESES[ultimo - 2].lower()}: {reais_curto(anterior)}" if anterior else "")
    elif anterior:
        variacao = por_mes[ultimo] / anterior - 1
        contexto_mes = (f"{'▲' if variacao > 0 else '▼'} {abs(variacao):.0%} sobre "
                        f"{MESES[ultimo - 2].lower()}")
        tom = "atencao" if variacao > 0 else "bom"
    por_tipo = pd.DataFrame(linhas).groupby("tipo")["valor"].sum()
    maior_tipo = por_tipo.idxmax()
    maior = max(linhas, key=lambda x: x["valor"])
    espera = max((dias_parado(x, hoje) for x in abertas), default=0)
    kpis([
        {"icone": "💰", "rotulo": "Custo no ano", "valor": f"R$ {reais_curto(total)}",
         "contexto": reais(total), "dica": f"{len(linhas)} lançamento(s)"},
        {"icone": "📅", "rotulo": MESES[ultimo - 1].capitalize(),
         "valor": f"R$ {reais_curto(por_mes[ultimo])}", "contexto": contexto_mes, "tom": tom,
         "dica": "Mês mais recente com lançamento, comparado ao mês anterior."},
        {"icone": "🏷️", "rotulo": "Maior causa", "valor": f"{por_tipo.max() / total:.0%}",
         "contexto": NOMES_TIPO[maior_tipo].lower()},
        {"icone": "🔺", "rotulo": "Maior lançamento", "valor": f"R$ {reais_curto(maior['valor'])}",
         "contexto": f"{maior['cliente']} · {periodo_br(maior)} · nº {maior['id']}",
         "dica": maior["descricao"]},
        {"icone": "🧾", "rotulo": "DPE em andamento", "valor": len(abertas),
         "contexto": f"a mais parada há {espera} dias" if abertas else "nenhuma pendente",
         "tom": "atencao" if abertas else "bom"},
    ])


def _filtros(linhas: list[Mapping[str, Any]], prefixo: str) -> tuple[int, str, str]:
    c1, c2, c3 = st.columns(3)
    anos = sorted({x["ano"] for x in linhas}, reverse=True)
    ano = c1.selectbox("Ano do serviço", anos, key=f"{prefixo}_ano")
    clientes = [TODOS, *sorted({x["cliente"] for x in linhas})]
    cliente = c2.selectbox("Cliente", clientes, key=f"{prefixo}_cliente")
    tipo = c3.selectbox("Custo com", [TODOS, *TIPOS_CUSTO], key=f"{prefixo}_tipo",
                        format_func=lambda t: NOMES_TIPO.get(t, t))
    return ano, cliente, tipo


def _tela_visao(linhas: list[Mapping[str, Any]], pode_editar: bool) -> None:
    ativos = [x for x in linhas if x["ativo"]]
    if not ativos:
        st.info("Ainda não há custos lançados."
                + (f" Comece pela aba {SECAO_LANCAMENTOS}." if pode_editar else ""))
        return
    ano, cliente, tipo = _filtros(ativos, "cnq_visao")
    recorte = filtrar(ativos, ano=ano, cliente=cliente, tipo=tipo)
    if not recorte:
        st.info("Nenhum custo para os filtros selecionados.")
        return
    hoje = date.today()
    _indicadores(recorte, [x for x in recorte if x["proxima_etapa"]], hoje)
    revisar = sum(bool(x["pendencia"]) for x in recorte)
    if revisar:
        st.caption(f":material/warning: {revisar} lançamento(s) a revisar; os valores já estão no total. "
                   f"Veja na aba “{SECAO_LANCAMENTOS}”.")
    st.plotly_chart(figura_mensal(recorte, ano), width="stretch", config=CONFIG_PLOTLY,
                    key="cnq_fig_mes")
    contencao = [x for x in recorte if x["tipo"] == TIPO_CONTENCAO]
    esquerda, direita = st.columns(2)
    esquerda.plotly_chart(figura_clientes(recorte), width="stretch", config=CONFIG_PLOTLY,
                          key="cnq_fig_cliente")
    if contencao:
        direita.plotly_chart(figura_empresas(contencao), width="stretch", config=CONFIG_PLOTLY,
                             key="cnq_fig_empresa")
    st.markdown("#### Ocorrências mais caras")
    st.dataframe(_com_centavos(ocorrencias(recorte), "Total"), hide_index=True, width="stretch", column_config={
        "Ocorrência": st.column_config.TextColumn(width="large"),
        "Total": st.column_config.Column("Total (R$)")})
    st.caption("Lançamentos com o mesmo KPM ou nota do cliente são somados na mesma ocorrência.")


# ---------------------------------------------------------------------------
# Lançamentos
# ---------------------------------------------------------------------------


def _campos(
    prefixo: str, opcoes: Mapping[str, Any], atual: Mapping[str, Any] | None = None
) -> dict[str, Any]:
    """Campos do lançamento, novos ou preenchidos com ``atual``.

    Fora de ``st.form`` de propósito: a empresa depende do tipo e as contas
    dependem do cliente.
    """
    hoje = date.today()
    atual = atual or {}

    def ativos(chave: str, atual_id: Any) -> dict[int, dict[str, Any]]:
        return {i: r for i, r in opcoes[chave].items() if r["ativo"] or i == atual_id}

    def indice(lista: list, valor: Any, padrao: int | None = None) -> int | None:
        return lista.index(valor) if valor in lista else padrao

    c1, c2, c3 = st.columns(3)
    tipo = c1.selectbox("Custo com *", TIPOS_CUSTO, index=indice(list(TIPOS_CUSTO),
                        atual.get("tipo"), 0), format_func=NOMES_TIPO.__getitem__,
                        key=f"{prefixo}_tipo")
    clientes = ativos("clientes", atual.get("cliente_id"))
    cliente_id = c2.selectbox("Cliente *", list(clientes), placeholder="Escolha",
                              index=indice(list(clientes), atual.get("cliente_id")),
                              format_func=lambda i: clientes[i]["codigo"],
                              key=f"{prefixo}_cliente")
    terceiro_id: int | None = PROPRIO_CLIENTE
    if tipo == TIPO_CONTENCAO:
        terceiros = ativos("terceiros", atual.get("terceiro_id"))
        lista = [*terceiros, PROPRIO_CLIENTE]
        padrao = (atual["terceiro_id"] or PROPRIO_CLIENTE) if atual else None
        terceiro_id = c3.selectbox(
            "Empresa que executou *", lista, index=indice(lista, padrao), placeholder="Escolha",
            format_func=lambda i: terceiros[i]["codigo"] if i else "Próprio cliente (débito)",
            key=f"{prefixo}_terceiro")
        # Ao editar sem trocar a empresa, o contrato gravado continua valendo.
        if (terceiro_id and terceiro_id != atual.get("terceiro_id")
                and not terceiros[terceiro_id]["autorizado"]):
            st.warning("Esta empresa não está na lista autorizada: Contrato = NÃO.")
    else:
        c3.text_input("Empresa", "Próprio cliente (débito)", disabled=True,
                      key=f"{prefixo}_empresa_fixa")

    c1, c2, c3, c4 = st.columns([1.2, 1, 1.3, 1.6])
    mes = c1.selectbox("Mês do serviço *", range(1, 13), index=atual.get("mes", hoje.month) - 1,
                       format_func=lambda m: MESES[m - 1].capitalize(), key=f"{prefixo}_mes")
    ano = c2.number_input("Ano *", 2000, 2100, atual.get("ano", hoje.year), key=f"{prefixo}_ano")
    valor = c3.text_input("Valor (R$) *", reais(atual["valor"])[3:] if atual else "",
                          placeholder="1.234,56", key=f"{prefixo}_valor")
    referencia = c4.text_input("KPM / nota do cliente", atual.get("referencia", ""), max_chars=80,
                               placeholder="KPM 11003450", key=f"{prefixo}_referencia",
                               help="Use o mesmo número em todos os custos da mesma ocorrência; "
                                    "a Visão geral soma tudo.")
    descricao = st.text_input("Descrição *", atual.get("descricao", ""), max_chars=500,
                              key=f"{prefixo}_descricao")
    observacao = st.text_area("Observações", atual.get("observacao", ""), height=68,
                              key=f"{prefixo}_observacao")
    cns = dict(opcoes["cns"])
    if atual.get("cn_id") and atual["cn_id"] not in cns:
        cns[atual["cn_id"]] = f"{atual['numero_cn']} (arquivada)"
    cn_id = st.selectbox("CN relacionada", list(cns), index=indice(list(cns), atual.get("cn_id")),
                         format_func=cns.__getitem__, placeholder="Opcional",
                         key=f"{prefixo}_cn")

    mesmo_cliente = bool(atual) and cliente_id == atual["cliente_id"]
    centro = (clientes[cliente_id]["centro_custo"] or "") if cliente_id else ""
    with st.expander("Contas (preenchidas pelo cliente)", expanded=bool(cliente_id) and not centro):
        colunas = st.columns(5)
        padroes = {
            "ent": ("Ent", ENT_PADRAO), "conta": ("Conta", CONTA_PADRAO),
            "sub_conta": ("Sub conta", SUB_CONTA_PADRAO), "centro_custo": ("C. Custo", centro),
            "ref": ("REF", centro),
        }
        contas = {}
        for coluna, (campo, (rotulo, padrao)) in zip(colunas, padroes.items()):
            # A chave leva o cliente: trocar o cliente traz as contas dele.
            contas[campo] = coluna.text_input(
                rotulo, atual[campo] if mesmo_cliente else padrao,
                key=f"{prefixo}_{campo}_{cliente_id}")
        if cliente_id and not centro:
            st.caption("Este cliente não tem centro de custo em Cadastros Mestres.")
    return {"tipo": tipo, "cliente_id": cliente_id, "terceiro_id": terceiro_id, "mes": mes,
            "ano": int(ano), "valor": valor, "referencia": referencia, "descricao": descricao,
            "observacao": observacao, "cn_id": cn_id, **contas}


def _preparar(dados: dict[str, Any]) -> dict[str, Any]:
    """Traduz a opção "próprio cliente"; empresa em branco não passa batida."""
    if dados["terceiro_id"] is None:
        raise ValueError("Empresa: escolha quem executou a contenção.")
    return {**dados, "terceiro_id": dados["terceiro_id"] or None}


def _novo_lancamento(opcoes: Mapping[str, Any], email: str) -> None:
    prefixo = f"cnq_novo_{st.session_state.get(_CONTADOR_NOVO, 0)}"
    dados = _campos(prefixo, opcoes)
    if st.button("Lançar custo", type="primary", key="cnq_novo_salvar"):
        def gravar() -> int:
            numero = criar_lancamento(_preparar(dados), email)
            # Prefixo novo = formulário em branco para o próximo.
            st.session_state[_CONTADOR_NOVO] = st.session_state.get(_CONTADOR_NOVO, 0) + 1
            return numero

        _executar(gravar, lambda n: f"Custo nº {n} lançado.")


def _detalhe(linha: Mapping[str, Any], opcoes: Mapping[str, Any], email: str) -> None:
    numero = linha["id"]
    with st.container(border=True):
        st.markdown(f"#### Custo nº {numero} · {reais(linha['valor'])}")
        rotulos = ["✏️ Editar", "✖ Cancelar"]  # identidade; o ícone vem de rotulo_material
        if linha["pendencia"]:
            rotulos.insert(0, "⚠ Revisar")
        abas = dict(zip(rotulos, st.tabs([rotulo_material(r) for r in rotulos])))
        if linha["pendencia"]:
            with abas["⚠ Revisar"]:
                st.warning("O que conferir:")
                st.text(linha["pendencia"])
                st.caption("Se houver algo errado, corrija antes em Editar. Depois registre "
                           "aqui a conclusão.")
                motivo = st.text_input("Conclusão da revisão *", max_chars=500,
                                       key=f"cnq_rev_motivo_{numero}")
                if st.button("Marcar como conferido", type="primary", key=f"cnq_rev_{numero}"):
                    _executar(lambda: concluir_revisao(numero, email, motivo=motivo),
                              f"Custo nº {numero} conferido.")
        with abas["✏️ Editar"]:
            # A versão na chave recarrega os campos depois de cada gravação.
            prefixo = f"cnq_ed_{numero}_{linha['atualizado_em']:%Y%m%d%H%M%S%f}"
            dados = _campos(prefixo, opcoes, linha)
            motivo = st.text_input("Motivo da alteração *", max_chars=500,
                                   key=f"{prefixo}_motivo",
                                   help="Registrado na trilha de auditoria.")
            if st.button("Salvar alterações", type="primary", key=f"cnq_ed_salvar_{numero}"):
                _executar(
                    lambda: atualizar_lancamento(numero, _preparar(dados), email, motivo=motivo),
                    lambda n: f"{n} campo(s) atualizado(s)." if n
                    else "Nenhuma alteração para salvar.")
        with abas["✖ Cancelar"]:
            motivo = st.text_input("Motivo do cancelamento *", max_chars=500,
                                   key=f"cnq_canc_motivo_{numero}")
            confirmado = confirmar_acao_sensivel(f"cnq_canc_conf_{numero}",
                                                 f"o cancelamento do custo nº {numero}")
            if st.button("Cancelar lançamento", key=f"cnq_canc_{numero}", disabled=not confirmado):
                _executar(lambda: cancelar_lancamento(numero, email, motivo=motivo),
                          f"Custo nº {numero} cancelado.")


def _tela_lancamentos(
    linhas: list[Mapping[str, Any]], opcoes: Mapping[str, Any] | None,
    usuario: Mapping[str, Any],
) -> None:
    email, nome = usuario["email"], usuario.get("nome") or usuario["email"]
    if opcoes is not None:
        with st.expander("Novo lançamento", expanded=not linhas, icon=material("add_circle")):
            _novo_lancamento(opcoes, email)
    if not linhas:
        st.info("Ainda não há custos lançados.")
        return
    ano, cliente, tipo = _filtros(linhas, "cnq_lanc")
    busca = st.text_input("Buscar", key="cnq_lanc_busca",
                          placeholder="Descrição, KPM, nota, empresa ou CN")
    recorte = filtrar(linhas, ano=ano, cliente=cliente, tipo=tipo, busca=busca)
    grupos = {
        FILTRO_ATIVOS: [x for x in recorte if x["ativo"]],
        FILTRO_REVISAR: [x for x in recorte if x["ativo"] and x["pendencia"]],
        FILTRO_CANCELADOS: [x for x in recorte if not x["ativo"]],
    }
    filtro = st.pills("Situação", list(grupos), default=FILTRO_ATIVOS, key="cnq_lanc_situacao",
                      label_visibility="collapsed",
                      format_func=lambda g: f"{g} · {len(grupos[g])}") or FILTRO_ATIVOS
    # Mais recentes primeiro.
    visiveis = sorted(grupos[filtro], key=lambda x: (x["ano"], x["mes"], x["id"]), reverse=True)
    if not visiveis:
        st.info("Nenhum lançamento para estes filtros.")
        return
    escolhida = _selecionada(visiveis, tabela_lancamentos(visiveis), "cnq_lanc_tabela", {
        "Valor": st.column_config.Column("Valor (R$)"), "Nº": st.column_config.NumberColumn(width="small"),
        "Descrição": st.column_config.TextColumn(width="medium")})
    st.caption(f"{len(visiveis)} lançamento(s) · {reais(sum(x['valor'] for x in visiveis))}")
    if escolhida is None:
        st.caption(":material/touch_app: Clique na caixa à esquerda de uma linha para abrir o "
                   "lançamento.")
    elif not escolhida["ativo"]:
        st.info("Cancelado. Motivo registrado:")
        st.text(escolhida["motivo_cancelamento"] or "—")
    elif opcoes is not None:
        _detalhe(escolhida, opcoes, email)
    else:
        with st.container(border=True):
            st.markdown(f"#### Custo nº {escolhida['id']} · {reais(escolhida['valor'])}")
            st.text(escolhida["descricao"])
            if escolhida["observacao"]:
                st.caption("Observações")
                st.text(escolhida["observacao"])
    c1, c2, _ = st.columns([1, 1.3, 1.7])
    c1.download_button(
        "Exportar lista (CSV)",
        tabela_exportacao(visiveis).to_csv(index=False, sep=";").encode("utf-8-sig"),
        file_name=f"custos_nao_qualidade_{ano}.csv", mime="text/csv", key="cnq_exportar",
        width="stretch", icon=material("download"))
    ativos = [x for x in reversed(visiveis) if x["ativo"]]
    if ativos:
        c2.download_button(
            "Formulário em Excel", gerar_formulario(ativos, nome), icon=material("download"),
            file_name=f"Custos da não Qualidade Cliente {ano}.xlsx", key="cnq_formulario",
            mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            width="stretch", help="Formulário Regime de Competência: as linhas da lista acima, "
                                  "no layout da planilha original.")


# ---------------------------------------------------------------------------
# DPE
# ---------------------------------------------------------------------------


def tabela_dpe(linhas: Iterable[Mapping[str, Any]], hoje: date) -> pd.DataFrame:
    def ultimo(linha: Mapping[str, Any]) -> str:
        return linha["etapas"][max(linha["etapas"])]["responsavel"] if linha["etapas"] else "—"

    return pd.DataFrame([{
        "Nº": x["id"], "Período": periodo_br(x), "Empresa": x["empresa"],
        "Valor": x["valor"], "Descrição": x["descricao"],
        "Parada há": dias_parado(x, hoje) if x["proxima_etapa"] else None,
        "Aguardando": (f"{x['proxima_etapa']}. {ETAPAS_DPE[x['proxima_etapa'] - 1]}"
                       if x["proxima_etapa"] else
                       "Concluída antes do sistema" if x["dpe_encerrada"] else "Concluída"),
        "Último responsável": ultimo(x),
    } for x in linhas])


def _passos_html(linha: Mapping[str, Any]) -> str:
    itens = []
    for numero, nome in enumerate(ETAPAS_DPE, 1):
        feita = linha["etapas"].get(numero)
        if feita:
            marca, cor = icone_html("check_circle"), COR_BOM
            detalhe = f"{feita['data']:%d/%m/%Y} · {escape(feita['responsavel'])}"
        elif numero == linha["proxima_etapa"]:
            marca, cor, detalhe = icone_html("arrow_forward"), "#e99a2b", "próxima etapa"
        elif linha["dpe_encerrada"]:
            marca, cor, detalhe = icone_html("remove"), TINTA_2, "concluída antes do sistema, sem data"
        else:
            marca, cor, detalhe = icone_html("radio_button_unchecked"), TINTA_2, ""
        itens.append(f"<div style='margin:3px 0'><span style='color:{cor};font-weight:700;"
                     f"display:inline-block;width:22px'>{marca}</span>{numero}. {escape(nome)}"
                     f"<span style='color:{TINTA_2};font-size:13px'> &nbsp;{detalhe}</span></div>")
    return "".join(itens)


def _detalhe_dpe(linha: Mapping[str, Any], usuario: Mapping[str, Any], pode_editar: bool) -> None:
    numero, email = linha["id"], usuario["email"]
    with st.container(border=True):
        st.markdown(f"#### DPE do custo nº {numero} · {reais(linha['valor'])}")
        st.markdown(_passos_html(linha), unsafe_allow_html=True)
        if not pode_editar:
            return
        if linha["dpe_encerrada"]:
            st.caption("Motivo do encerramento:")
            st.text(linha["dpe_encerrada"])
            motivo = st.text_input("Motivo para reabrir *", max_chars=500,
                                   key=f"cnq_dpe_reabrir_motivo_{numero}")
            if st.button("Reabrir DPE", key=f"cnq_dpe_reabrir_{numero}"):
                _executar(lambda: reabrir_dpe(numero, email, motivo=motivo),
                          f"DPE do custo nº {numero} reaberta.")
            return
        proxima, hoje = linha["proxima_etapa"], date.today()
        if proxima:
            with st.form(f"cnq_dpe_{numero}_{proxima}"):
                st.markdown(f"**{proxima}. {ETAPAS_DPE[proxima - 1]}**")
                c1, c2 = st.columns([1, 2])
                data = c1.date_input("Data *", hoje, max_value=hoje, format="DD/MM/YYYY",
                                     key=f"cnq_dpe_data_{numero}_{proxima}")
                responsavel = c2.text_input("Responsável *", usuario.get("nome") or "",
                                            max_chars=200, key=f"cnq_dpe_resp_{numero}_{proxima}")
                enviado = st.form_submit_button("Registrar etapa", type="primary")
            if enviado:
                _executar(lambda: registrar_etapa(numero, proxima, data, responsavel, email),
                          f"Etapa {proxima} do custo nº {numero} registrada.")
        if not linha["etapas"]:
            return
        with st.expander("Corrigir ou desfazer etapa"):
            etapa = st.selectbox("Etapa", sorted(linha["etapas"], reverse=True),
                                 format_func=lambda e: f"{e}. {ETAPAS_DPE[e - 1]}",
                                 key=f"cnq_dpe_corr_{numero}_{len(linha['etapas'])}")
            feita = linha["etapas"][etapa]
            chave = f"{numero}_{etapa}"
            c1, c2 = st.columns([1, 2])
            data = c1.date_input("Data", feita["data"], max_value=hoje, format="DD/MM/YYYY",
                                 key=f"cnq_dpe_cdata_{chave}")
            responsavel = c2.text_input("Responsável", feita["responsavel"], max_chars=200,
                                        key=f"cnq_dpe_cresp_{chave}")
            motivo = st.text_input("Motivo *", max_chars=500, key=f"cnq_dpe_cmot_{chave}")
            c1, c2 = st.columns(2)
            if c1.button("Salvar correção", width="stretch", key=f"cnq_dpe_salvar_{chave}"):
                _executar(lambda: registrar_etapa(numero, etapa, data, responsavel, email,
                                                  motivo=motivo), f"Etapa {etapa} corrigida.")
            ultima = etapa == max(linha["etapas"])
            if c2.button("Desfazer etapa", width="stretch", disabled=not ultima,
                         help=None if ultima else "Só a etapa mais recente pode ser desfeita.",
                         key=f"cnq_dpe_desfazer_{chave}"):
                _executar(lambda: desfazer_ultima_etapa(numero, email, motivo=motivo),
                          lambda e: f"Etapa {e} do custo nº {numero} desfeita.")


def _encerrar_antigas(abertas: list[Mapping[str, Any]], email: str) -> None:
    """Encerra de uma vez o que terminou antes de o sistema existir."""
    st.caption("Para serviços cuja nota já foi concluída fora do sistema. Nenhuma data é "
               "inventada: eles saem da fila com o motivo e podem ser reabertos.")
    periodos = sorted({(x["ano"], x["mes"]) for x in abertas})
    c1, c2 = st.columns([1, 3])
    ate = c1.selectbox("Serviços até", periodos, key="cnq_enc_ate",
                       format_func=lambda p: f"{MESES[p[1] - 1][:3].capitalize()}/{p[0]}")
    alvo = {x["id"]: x for x in abertas if (x["ano"], x["mes"]) <= ate}
    manter = c2.multiselect(
        "Menos estes (continuam em andamento)", list(alvo), key="cnq_enc_manter",
        placeholder="Opcional",
        format_func=lambda i: f"nº {i} · {alvo[i]['empresa']} · {alvo[i]['descricao'][:50]}")
    ids = [i for i in alvo if i not in manter]
    motivo = st.text_input("Motivo *", max_chars=500, key="cnq_enc_motivo",
                           placeholder="Ex.: notas concluídas antes do sistema")
    valor = reais(sum(alvo[i]["valor"] for i in ids))
    confirmado = confirmar_acao_sensivel(
        "cnq_enc_conf", f"o encerramento de {len(ids)} DPE(s), somando {valor}")
    if st.button("Encerrar DPEs", key="cnq_enc_gravar", disabled=not (confirmado and ids)):
        _executar(lambda: encerrar_dpes(ids, email, motivo=motivo),
                  lambda n: f"{n} DPE(s) encerrada(s).")


def _tela_dpe(
    linhas: list[Mapping[str, Any]], usuario: Mapping[str, Any], pode_editar: bool
) -> None:
    dpes = [x for x in linhas if x["ativo"] and x["terceiro_id"]]
    if not dpes:
        st.info("Nenhum serviço de terceiros lançado. A DPE vale só para contenção externa feita "
                "por empresa contratada.")
        return
    hoje = date.today()
    grupos = {DPE_ABERTAS: [x for x in dpes if x["proxima_etapa"]]}
    contagem = pd.Series([x["proxima_etapa"] for x in grupos[DPE_ABERTAS]]).value_counts()
    for etapa in sorted(int(e) for e in contagem.index):
        grupos[f"Etapa {etapa}"] = [x for x in dpes if x["proxima_etapa"] == etapa]
    grupos[DPE_CONCLUIDAS] = [x for x in dpes if not x["proxima_etapa"]]
    abertas = grupos[DPE_ABERTAS]
    mais_parada = max(abertas, key=lambda x: dias_parado(x, hoje), default=None)
    gargalo = int(contagem.idxmax()) if abertas else None
    kpis([
        {"icone": "🧾", "rotulo": "Em andamento", "valor": len(abertas),
         "contexto": f"{reais(sum(x['valor'] for x in abertas))} a concluir",
         "tom": None if abertas else "bom"},
        {"icone": "🚧", "rotulo": "Onde mais param",
         "valor": f"Etapa {gargalo}" if gargalo else "—",
         "contexto": f"{int(contagem.max())} aguardando" if gargalo else "nada aguardando",
         "dica": ETAPAS_DPE[gargalo - 1] if gargalo else ""},
        {"icone": "⏳", "rotulo": "A mais parada",
         "valor": f"{dias_parado(mais_parada, hoje)} dias" if mais_parada else "—",
         "contexto": f"{mais_parada['empresa']} · nº {mais_parada['id']}" if mais_parada else "",
         "tom": "atencao" if mais_parada else "bom"},
        {"icone": "✅", "rotulo": "Concluídas", "valor": len(grupos[DPE_CONCLUIDAS]),
         "contexto": f"de {len(dpes)} serviços de terceiros",
         "progresso": len(grupos[DPE_CONCLUIDAS]) / len(dpes)},
    ])
    chave = "cnq_dpe_filtro"
    if st.session_state.get(chave) not in grupos:  # a etapa filtrada esvaziou
        st.session_state[chave] = DPE_ABERTAS
    filtro = st.pills("Situação da DPE", list(grupos), key=chave, label_visibility="collapsed",
                      format_func=lambda g: f"{g} · {len(grupos[g])}") or DPE_ABERTAS
    visiveis = sorted(grupos[filtro], key=lambda x: (x["ano"], x["mes"], x["id"]))
    if not visiveis:
        st.success("Nenhuma DPE em andamento." if filtro == DPE_ABERTAS
                   else "Nenhuma DPE concluída ainda.")
        return
    escolhida = _selecionada(visiveis, tabela_dpe(visiveis, hoje), "cnq_dpe_tabela", {
        "Valor": st.column_config.Column("Valor (R$)"), "Nº": st.column_config.NumberColumn(width="small"),
        "Parada há": st.column_config.NumberColumn(format="%d dias"),
        "Descrição": st.column_config.TextColumn(width="medium"),
        "Aguardando": st.column_config.TextColumn(width="medium")})
    if escolhida is None:
        st.caption(":material/touch_app: Clique na caixa à esquerda de uma linha para ver as etapas"
                   + (" e registrar a próxima." if pode_editar else "."))
    else:
        _detalhe_dpe(escolhida, usuario, pode_editar)
    if pode_editar and abertas:
        with st.expander("Encerrar DPEs concluídas antes do sistema", icon=material("archive")):
            _encerrar_antigas(abertas, usuario["email"])


# ---------------------------------------------------------------------------
# Importação da planilha
# ---------------------------------------------------------------------------


@st.cache_data(show_spinner="Lendo a planilha…", max_entries=4)
def _plano_em_cache(url: str, versao: tuple, email: str, conteudo: bytes, nome: str, ano: int):
    return planejar_importacao(conteudo, nome, email, ano)


def _tela_importar(usuario: Mapping[str, Any], versao: tuple) -> None:
    st.caption("Traz os lançamentos da planilha “Custos da não Qualidade Cliente”. Pode enviar a "
               "planilha atualizada quantas vezes quiser: só entra o que ainda não foi lançado.")
    arquivo = st.file_uploader("Planilha de custos (.xlsx ou .xlsm)", type=["xlsx", "xlsm"],
                               key="cnq_importar_arquivo",
                               max_upload_size=MAX_SPREADSHEET_FILE_MB)
    if arquivo is None:
        return
    prefixo = f"cnq_importar_{getattr(arquivo, 'file_id', arquivo.name)}"
    coluna, _ = st.columns([1, 3])
    ano = int(coluna.number_input("Ano dos serviços", 2000, 2100, ano_do_arquivo(arquivo.name),
                                  key=f"{prefixo}_ano",
                                  help="A planilha só traz o mês. Confira o ano."))
    try:
        plano = _plano_em_cache(url_configurada(), versao, usuario["email"], arquivo.getvalue(),
                                arquivo.name, ano)
    except _ERROS as erro:
        exibir_erro_operacao(logger, "Falha ao ler a planilha de custos.",
                             "Não foi possível ler a planilha", erro)
        return
    kpis([
        {"icone": "📄", "rotulo": "Total da planilha", "valor": f"R$ {reais_curto(plano.total_planilha)}",
         "contexto": reais(plano.total_planilha), "dica": "Soma de todas as linhas com valor."},
        {"icone": "➕", "rotulo": "Novos", "valor": len(plano.itens),
         "contexto": reais(sum(i["valor"] for i in plano.itens))},
        {"icone": "✔", "rotulo": "Já lançados", "valor": plano.ja_lancados,
         "contexto": "serão ignorados"},
        {"icone": "⚠", "rotulo": "Pendências", "valor": len(plano.pendencias),
         "contexto": "não entram" if plano.pendencias else "nenhuma",
         "tom": "atencao" if plano.pendencias else "bom"},
    ])
    if plano.pendencias:
        st.dataframe(plano.tabela_pendencias(), hide_index=True, width="stretch")
    if not plano.itens:
        st.success("Nada novo para importar.")
        return
    tabela = plano.tabela()
    tabela["Valor"] = [reais(v)[3:] for v in tabela["Valor"]]
    editada = st.data_editor(
        tabela, hide_index=True, width="stretch", num_rows="fixed",
        disabled=[c for c in tabela.columns if c != "Importar"], key=f"{prefixo}_{ano}_{versao[0]}",
        column_config={"Importar": st.column_config.CheckboxColumn(width=100),
                       "Linha": st.column_config.NumberColumn(width="small"),
                       "Valor": st.column_config.TextColumn("Valor (R$)", alignment="right"),
                       "Descrição": st.column_config.TextColumn(width="medium"),
                       "Atenção": st.column_config.TextColumn(width="large")})
    if any(i["parecido"] for i in plano.itens):
        st.warning("As linhas desmarcadas são parecidas com custos já lançados. Se for uma "
                   "correção, edite o lançamento existente em vez de importar.")
    linhas = editada.loc[editada["Importar"], "Linha"].tolist()
    if st.button(f"Importar {len(linhas)} lançamento(s)", type="primary",
                 key="cnq_importar_gravar", disabled=not linhas):
        _executar(lambda: executar_importacao(plano, linhas, usuario["email"]),
                  lambda n: f"{n} lançamento(s) importado(s) de {arquivo.name}.")


# ---------------------------------------------------------------------------
# Entrada
# ---------------------------------------------------------------------------


@st.fragment
def _conteudo(usuario: Mapping[str, Any]) -> None:
    """Só os Custos rodam de novo ao trocar de aba ou filtro (não o app inteiro)."""
    secoes = [SECAO_VISAO, SECAO_LANCAMENTOS, SECAO_DPE]
    if tem_permissao(usuario, PERMISSAO_IMPORTAR):
        secoes.append(SECAO_IMPORTAR)
    secao = barra_abas(secoes, "custos", gestao=[SECAO_IMPORTAR])
    mensagem = st.session_state.pop(_MENSAGEM, None)
    if mensagem:
        st.success(mensagem)
    with area_secao("custos", secao):
        pode_editar = tem_permissao(usuario, PERMISSAO_EDITAR)
        email, url = usuario["email"], url_configurada()
        try:
            versao = versao_custos()
            linhas = _lancamentos_em_cache(url, versao, email)
            opcoes = (_opcoes_em_cache(url, versao, email)
                      if secao == SECAO_LANCAMENTOS and pode_editar else None)
        except _ERROS as erro:
            exibir_erro_operacao(logger, "Falha ao carregar os custos da não qualidade.",
                                 "Não foi possível carregar os custos", erro)
            return
        if secao == SECAO_LANCAMENTOS:
            _tela_lancamentos(linhas, opcoes, usuario)
        elif secao == SECAO_DPE:
            _tela_dpe(linhas, usuario, pode_editar)
        elif secao == SECAO_IMPORTAR:
            _tela_importar(usuario, versao)
        else:
            _tela_visao(linhas, pode_editar)


def render_custos(usuario: Mapping[str, Any]) -> None:
    if not tem_permissao(usuario, PERMISSAO_VER):
        st.error("Seu perfil não tem acesso aos custos da não qualidade.")
        return
    _conteudo(usuario)


__all__ = [
    "PAINEL_CUSTOS",
    "SECAO_DPE",
    "SECAO_IMPORTAR",
    "SECAO_LANCAMENTOS",
    "SECAO_VISAO",
    "dias_parado",
    "figura_clientes",
    "figura_empresas",
    "figura_mensal",
    "filtrar",
    "ocorrencias",
    "reais",
    "reais_curto",
    "render_custos",
    "tabela_dpe",
    "tabela_exportacao",
    "tabela_lancamentos",
]
