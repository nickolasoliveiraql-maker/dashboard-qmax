from __future__ import annotations

from datetime import date, timedelta
from io import BytesIO
import logging
from time import monotonic
from typing import Any
import zipfile

import openpyxl
import pandas as pd
import plotly.graph_objects as go
import streamlit as st
from sqlalchemy.exc import SQLAlchemyError

from config.settings import MAX_SPREADSHEET_FILE_MB
from core.dashboard_imports import validar_planilha_conteudo
from core.pagination import (
    exibir_controles_paginacao,
    parametros_paginacao,
    separar_pagina,
)
from core.business_rules import (
    DIAS_ATRASO_CRITICO,
    DIAS_ATRASO_CRITICO_ALTA,
    DIAS_AVISO_PRAZO,
    SITUACAO_A_VENCER,
    SITUACAO_CONCLUIDA,
    SITUACAO_CRITICA,
    SITUACAO_NO_PRAZO,
    SITUACAO_SEM_PRAZO,
    SITUACAO_VENCIDA,
    situacao_prazo_etapa,
)
from core.time_utils import converter_para_horario_local
from core.ui_feedback import (
    exibir_erro_operacao,
    formatar_status,
    mensagem_erro_operacao,
    normalizar_status_visual,
)
from core.auth import (
    PAPEIS_AUDITORIA,
    TAMANHO_MINIMO_MOTIVO,
    listar_usuarios,
    listar_usuarios_para_responsaveis,
    tem_permissao,
)
from core.organograma_semanal import render_organograma_semanal
from database.calibration_store import (
    exportar_dataframe_csv,
    exportar_dataframe_excel,
)
from core.gantt_visual import (
    MAX_CNS,
    carga_semanal,
    etapas_da_semana,
    figura_cn,
    figura_gantt,
    resumo_cns,
    rotulo_semana,
)
from core.ui_kit import (
    AZUL,
    CONFIG_PLOTLY,
    COR_SITUACAO,
    area_secao,
    barra_abas,
    colorir,
    estilizar_figura,
    kpis,
    numero_br,
    recarregar,
)
from database.engine import obter_engine as _engine
from database.engine import url_configurada
from database.cn_store import (
    CRITICIDADES,
    ETAPAS_CN,
    FAMILIA_REFERENCIA_GLOBAL,
    MOTIVO_IMPORTACAO_REFERENCIAS,
    arquivar_cn,
    arquivar_cns_importadas,
    arquivar_todas_cns,
    atualizar_cn,
    atualizar_etapa,
    baixar_backup_cns,
    carregar_auditoria,
    carregar_auditoria_administracao,
    carregar_cns,
    carregar_notificacoes,
    carregar_referencias_cns,
    carregar_responsaveis,
    carregar_todas_notificacoes_administracao,
    confirmar_recebimento_etapa,
    criar_cn,
    criar_backup_cns,
    data_para_iso,
    importar_cns,
    administrar_responsavel,
    listar_numeros_cns_importadas,
    listar_responsaveis_administracao,
    listar_cns_arquivadas,
    listar_cns_sem_cadastro,
    listar_backups_cns,
    marcar_notificacao_lida,
    processar_notificacoes_cns,
    registrar_alerta_importacao,
    reimportar_base_cns,
    restaurar_cn,
    salvar_referencias_cns,
    salvar_responsavel,
    versao_dados_cns,
)


logger = logging.getLogger(__name__)


@st.cache_data(ttl=600, max_entries=8, show_spinner=False)
def _cns_em_cache(database_url: str, versao: tuple, hoje: date) -> pd.DataFrame:
    """CNs em memória. A chave inclui a versão dos dados (muda a cada
    gravação auditada, de qualquer usuário) e o dia (o status depende da
    data), então a tela nunca mostra CN desatualizada."""
    return carregar_cns(database_url)


def _carregar_cns_tela() -> pd.DataFrame:
    url = url_configurada()
    return _cns_em_cache(url, versao_dados_cns(url), date.today())

_COLUNAS_ETAPAS = dict(zip(ETAPAS_CN, "GHIJKLMNOP"))
_COLUNAS_IMPORTACAO = {
    "numero_cn": 0,
    "familia": 1,
    "descricao": 2,
    "codigo_linha": 3,
    "codigo_cn": 4,
    "resumo_modificacao": 5,
    "observacao": 16,
    "status_legado": 17,
}


def _valor_texto(valor: Any) -> str:
    return "" if valor is None else str(valor).strip()


def _campo_motivo(chave: str, rotulo: str = "Motivo (obrigatório)") -> str:
    """Campo de motivo exigido pela rastreabilidade (IATF 16949 §7.5.3)."""
    return st.text_input(
        rotulo,
        key=chave,
        placeholder=f"Mínimo de {TAMANHO_MINIMO_MOTIVO} caracteres",
    ).strip()


def _motivo_valido(motivo: str) -> bool:
    return len(motivo) >= TAMANHO_MINIMO_MOTIVO


def analisar_planilha_cns(conteudo: bytes) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    validar_planilha_conteudo(conteudo, "controle_cns.xlsx")
    try:
        workbook = openpyxl.load_workbook(
            BytesIO(conteudo),
            data_only=True,
            read_only=True,
        )
    except (
        OSError,
        ValueError,
        zipfile.BadZipFile,
        openpyxl.utils.exceptions.InvalidFileException,
    ) as erro:
        raise ValueError("O arquivo não é uma planilha Excel válida.") from erro
    try:
        nome_controle = "CONTROLE DE CN'S 2026"
        if nome_controle not in workbook.sheetnames:
            raise ValueError(f"A planilha deve conter a aba '{nome_controle}'.")
        if "Planilha1" not in workbook.sheetnames:
            raise ValueError("A planilha deve conter a aba de referência 'Planilha1'.")
        ws = workbook[nome_controle]
        apoio = workbook["Planilha1"]
        linhas_apoio = list(
            apoio.iter_rows(min_row=1, max_col=4, values_only=True)
        )
        referencias_planilha = [
            {
                "familia": _valor_texto(linha[0]),
                "descricao": _valor_texto(linha[2]),
                "codigo_linha": _valor_texto(linha[3]),
            }
            for linha in linhas_apoio
            if any(_valor_texto(linha[indice]) for indice in (0, 2, 3))
        ]
        st.session_state["_referencias_cns"] = {
            "familias": sorted(
                {
                    _valor_texto(linha[0])
                    for linha in linhas_apoio
                    if _valor_texto(linha[0])
                }
            ),
            "descricoes": sorted(
                {
                    _valor_texto(linha[2])
                    for linha in linhas_apoio
                    if _valor_texto(linha[2])
                }
            ),
            "codigo_linha": {
                _valor_texto(linha[2]).casefold(): _valor_texto(linha[3])
                for linha in linhas_apoio
                if _valor_texto(linha[2])
            },
            "linhas": referencias_planilha,
        }
        linha_por_descricao = {
            _valor_texto(linha[2]).casefold(): _valor_texto(linha[3])
            for linha in linhas_apoio
            if _valor_texto(linha[2])
        }
        linha_por_familia_descricao = {
            (
                _valor_texto(linha[0]).casefold(),
                _valor_texto(linha[2]).casefold(),
            ): _valor_texto(linha[3])
            for linha in linhas_apoio
            if _valor_texto(linha[0]) and _valor_texto(linha[2])
        }
        registros: list[dict[str, Any]] = []
        alertas: list[dict[str, Any]] = []
        for numero_linha, linha in enumerate(
            ws.iter_rows(min_row=3, max_col=18, values_only=True),
            start=3,
        ):
            valores = list(linha)
            if not any(valor is not None for valor in valores):
                continue
            codigo = _valor_texto(valores[_COLUNAS_IMPORTACAO["codigo_cn"]])
            if not codigo:
                continue
            descricao = _valor_texto(valores[_COLUNAS_IMPORTACAO["descricao"]])
            registro: dict[str, Any] = {
                campo: _valor_texto(valores[indice])
                for campo, indice in _COLUNAS_IMPORTACAO.items()
                if campo not in {"status_legado"}
            }
            registro["numero_cn"] = _valor_texto(
                valores[_COLUNAS_IMPORTACAO["numero_cn"]]
            ) or codigo
            registro["codigo_linha"] = linha_por_familia_descricao.get(
                (
                    registro["familia"].casefold(),
                    descricao.casefold(),
                ),
                linha_por_descricao.get(descricao.casefold(), ""),
            )
            if not registro["codigo_linha"]:
                alertas.append(
                    {
                        "numero_cn": registro["numero_cn"],
                        "coluna": "D",
                        "linha": numero_linha,
                        "detalhe": (
                            f"Linha {numero_linha}, coluna D: descrição "
                            f"'{descricao}' não encontrada na Planilha1 coluna C."
                        ),
                    }
                )
            registro["responsavel_email"] = ""
            datas: dict[str, str] = {}
            for etapa, letra in _COLUNAS_ETAPAS.items():
                indice_coluna = ord(letra) - ord("A")
                data, alerta = data_para_iso(valores[indice_coluna], letra, numero_linha)
                datas[etapa] = data
                if alerta:
                    alertas.append(
                        {
                            "numero_cn": registro["numero_cn"],
                            "coluna": letra,
                            "linha": numero_linha,
                            "detalhe": alerta,
                        }
                    )
            registro["etapas"] = datas
            registros.append(registro)
        return registros, alertas
    finally:
        workbook.close()


def _formatar_data(valor: Any) -> date | None:
    if valor is None or pd.isna(valor) or str(valor).upper() == "NA":
        return None
    try:
        return date.fromisoformat(str(valor)[:10])
    except ValueError:
        return None


def _formatar_data_hora_local(valor: Any) -> str:
    if valor is None or pd.isna(valor):
        return "—"
    try:
        data_hora = pd.Timestamp(valor)
    except (TypeError, ValueError, OverflowError):
        return _valor_texto(valor) or "—"
    if pd.isna(data_hora):
        return "—"
    if data_hora.tzinfo is None:
        data_hora = data_hora.tz_localize("UTC")
    return converter_para_horario_local(data_hora.to_pydatetime()).strftime(
        "%d/%m/%Y %H:%M:%S"
    )


def _formatar_identificador_cn(valor: Any) -> str:
    texto = _valor_texto(valor)
    if not texto:
        return "CN #—"
    if texto.isdigit():
        return f"CN #{int(texto):03d}"
    if texto.upper().startswith("CN #"):
        return texto
    return f"CN #{texto}"


def _normalizar_status_visual(valor: Any) -> str:
    return normalizar_status_visual(_valor_texto(valor))


def _contagens_status(dataframe: pd.DataFrame) -> dict[str, int]:
    status = dataframe["status"].map(_normalizar_status_visual)
    return {
        "IMPLEMENTADO": int(status.eq("IMPLEMENTADO").sum()),
        "PROGRAMADO": int(status.eq("PROGRAMADO").sum()),
        "ATRASADO": int(status.eq("ATRASADO").sum()),
        "OUTROS": int(
            (~status.isin(("IMPLEMENTADO", "PROGRAMADO", "ATRASADO"))).sum()
        ),
    }


def _figura_contagem(dataframe: pd.DataFrame, coluna: str, titulo: str) -> Any:
    serie = dataframe[coluna].fillna("Não informado").astype(str)
    total = len(serie)
    contagem = serie.value_counts().head(8).sort_values()
    rotulos = [f"{v} ({numero_br(v / total * 100 if total else 0)}%)" for v in contagem.values]
    figura = go.Figure(go.Bar(
        x=contagem.values, y=contagem.index, orientation="h", marker_color=AZUL,
        text=rotulos, textposition="outside", cliponaxis=False,
        hovertemplate="%{y}: %{x} CN(s)<extra></extra>",
    ))
    estilizar_figura(figura, titulo, max(250, len(contagem) * 32 + 80), showlegend=False)
    figura.update_xaxes(visible=False, range=[0, max(contagem.max(), 1) * 1.4])
    figura.update_yaxes(showgrid=False)
    return figura


def _figura_por_mes(meses: pd.Series, titulo: str) -> Any:
    """Colunas por mês (ordem cronológica) com o valor no topo."""
    contagem = meses.value_counts().sort_index()
    figura = go.Figure(go.Bar(
        x=contagem.index, y=contagem.values, marker_color=AZUL, text=contagem.values,
        textposition="outside", cliponaxis=False,
        hovertemplate="%{x}: %{y} CN(s)<extra></extra>",
    ))
    estilizar_figura(figura, titulo, 300, showlegend=False)
    figura.update_yaxes(visible=False, range=[0, max(contagem.max(), 1) * 1.25])
    figura.update_xaxes(showgrid=False, type="category")
    return figura


def _indicadores_dashboard(dataframe: pd.DataFrame) -> dict[str, int]:
    contagens = _contagens_status(dataframe)
    pendentes = dataframe["status_confirmacao"].fillna("PENDENTE").astype(str).str.strip().str.upper().eq("PENDENTE")
    criticidade = dataframe["criticidade"].fillna("").astype(str).str.strip().str.casefold()
    status = dataframe["status"].map(_normalizar_status_visual)
    alta = criticidade.eq("alta")
    return {
        "total": len(dataframe),
        "implementadas": contagens["IMPLEMENTADO"],
        "programadas": contagens["PROGRAMADO"],
        "atrasadas": contagens["ATRASADO"],
        "pendentes_confirmacao": int(pendentes.sum()),
        "criticas": int(alta.sum()),
        "criticas_atrasadas": int((alta & status.eq("ATRASADO")).sum()),
        "sem_status": contagens["OUTROS"],
    }


def _acoes_prioritarias(
    dataframe: pd.DataFrame,
    hoje: date | None = None,
) -> pd.DataFrame:
    hoje = hoje or date.today()
    acoes: list[dict[str, Any]] = []
    for registro in dataframe.to_dict("records"):
        for etapa in registro.get("etapas") or []:
            prazo = _formatar_data(etapa.get("data_planejada"))
            status = _valor_texto(etapa.get("status_calculado")).upper()
            if prazo is None or _formatar_data(etapa.get("data_conclusao")) is not None:
                continue
            dias = (prazo - hoje).days
            if status == "ATRASADO":
                situacao = "Atrasada"
            elif 0 <= dias <= 14:
                situacao = "Prazo próximo"
            else:
                continue
            acoes.append(
                {
                    "CN": _formatar_identificador_cn(registro["numero_cn"]),
                    "Etapa": etapa["etapa"],
                    "Situação": situacao,
                    "Prazo": prazo,
                    "Dias": abs(dias) if situacao == "Atrasada" else dias,
                    "Responsável": etapa.get("responsavel_email") or "—",
                    "Criticidade": registro.get("criticidade") or "—",
                }
            )
    return pd.DataFrame(acoes).sort_values(
        ["Situação", "Dias", "Prazo"],
        ascending=[True, False, True],
        kind="stable",
        ignore_index=True,
    ) if acoes else pd.DataFrame(
        columns=[
            "CN", "Etapa", "Situação", "Prazo", "Dias",
            "Responsável", "Criticidade",
        ]
    )


def _gerar_dashboard(dataframe: pd.DataFrame) -> None:
    if dataframe.empty:
        st.info("Cadastre uma CN ou importe a planilha para iniciar o acompanhamento.")
        return
    filtros = st.columns(3)
    familia_selecionada = filtros[0].selectbox(
        "Família",
        ["Todas", *sorted(dataframe["familia"].fillna("Não informada").astype(str).unique())],
        key="dashboard_cns_familia",
    )
    status_selecionado = filtros[1].selectbox(
        "Status",
        ["Todos", "IMPLEMENTADO", "PROGRAMADO", "ATRASADO", "OUTROS"],
        key="dashboard_cns_status",
    )
    criticidade_selecionada = filtros[2].selectbox(
        "Criticidade",
        ["Todas", *sorted(dataframe["criticidade"].fillna("Não informada").astype(str).unique())],
        key="dashboard_cns_criticidade",
    )
    dataframe = dataframe.copy()
    if familia_selecionada != "Todas":
        dataframe = dataframe[
            dataframe["familia"].fillna("Não informada").astype(str)
            == familia_selecionada
        ]
    if status_selecionado != "Todos":
        status_normalizado = dataframe["status"].map(_normalizar_status_visual)
        dataframe = dataframe[
            ~status_normalizado.isin(("IMPLEMENTADO", "PROGRAMADO", "ATRASADO"))
            if status_selecionado == "OUTROS"
            else status_normalizado == status_selecionado
        ]
    if criticidade_selecionada != "Todas":
        dataframe = dataframe[
            dataframe["criticidade"].fillna("Não informada").astype(str)
            == criticidade_selecionada
        ]
    if dataframe.empty:
        st.info("Nenhuma CN corresponde aos filtros selecionados.")
        return
    indicadores = _indicadores_dashboard(dataframe)
    total = indicadores["total"] or 1
    soma_status = (
        indicadores["implementadas"]
        + indicadores["programadas"]
        + indicadores["atrasadas"]
    )
    kpis([
        {"icone": "📋", "rotulo": "Total de CNs", "valor": indicadores["total"],
         "contexto": f"{soma_status} com status classificado"
         + (f" · {indicadores['sem_status']} sem status" if indicadores["sem_status"] else "")},
        {"icone": "🟢", "rotulo": "Implementadas", "valor": indicadores["implementadas"],
         "contexto": f"{indicadores['implementadas'] / total:.0%} do total",
         "progresso": indicadores["implementadas"] / total, "tom": "bom"},
        {"icone": "🟡", "rotulo": "Programadas", "valor": indicadores["programadas"],
         "contexto": f"{indicadores['programadas'] / total:.0%} do total"},
        {"icone": "🔴", "rotulo": "Atrasadas", "valor": indicadores["atrasadas"],
         "contexto": f"{indicadores['atrasadas'] / total:.0%} do total",
         "tom": "alerta" if indicadores["atrasadas"] else None},
        {"icone": "📨", "rotulo": "Pendentes de confirmação",
         "valor": indicadores["pendentes_confirmacao"],
         "contexto": "aguardando o recebimento",
         "tom": "atencao" if indicadores["pendentes_confirmacao"] else None},
        {"icone": "⚠️", "rotulo": "CNs críticas", "valor": indicadores["criticas"],
         "contexto": f"{indicadores['criticas_atrasadas']} crítica(s) atrasada(s)",
         "tom": "alerta" if indicadores["criticas_atrasadas"] else None},
    ])

    registros = dataframe.to_dict("records")
    st.markdown("##### :material/priority_high: Atenção prioritária")
    acoes = _acoes_prioritarias(dataframe)
    if acoes.empty:
        st.success("Nenhuma etapa atrasada ou próxima do prazo nos próximos 14 dias.",
                   icon=":material/check_circle:")
    else:
        exibicao = acoes.head(10)
        st.dataframe(
            colorir(exibicao, {"Situação": COR_SITUACAO}),
            hide_index=True,
            width="stretch",
            column_config={
                "Prazo": st.column_config.DateColumn("Prazo", format="DD/MM/YYYY"),
                "Dias": st.column_config.ProgressColumn(
                    "Dias", format="%d", min_value=0,
                    max_value=max(int(exibicao["Dias"].max()), 1),
                    help="Atrasada: dias de atraso · Prazo próximo: dias até o prazo",
                ),
            },
        )
    etapas_atrasadas = [
        {
            "CN": _formatar_identificador_cn(registro["numero_cn"]),
            "Etapa": etapa["etapa"],
        }
        for registro in registros
        for etapa in (registro.get("etapas") or [])
        if etapa.get("status_calculado") == "ATRASADO"
    ]
    resumo_colunas = st.columns(2)
    with resumo_colunas[0]:
        st.plotly_chart(
            _figura_contagem(dataframe, "familia", "CNs por família"),
            width="stretch", config=CONFIG_PLOTLY,
        )
    with resumo_colunas[1]:
        atrasos = pd.DataFrame(etapas_atrasadas)
        if atrasos.empty:
            st.markdown("##### Etapas com mais atrasos")
            st.success("Nenhuma etapa atrasada.", icon=":material/check_circle:")
        else:
            st.plotly_chart(
                _figura_contagem(atrasos, "Etapa", "Etapas com mais atrasos"),
                width="stretch", config=CONFIG_PLOTLY,
            )

    lead_times: list[int] = []
    aderencias: list[bool] = []
    implementacoes: list[dict[str, str]] = []
    for registro in registros:
        etapas_registro = registro.get("etapas") or []
        # data_conclusao pendente chega como NaN (verdadeiro em Python):
        # só conta como concluída a etapa com data de conclusão válida.
        concluidas = [
            etapa
            for etapa in etapas_registro
            if pd.notna(pd.to_datetime(etapa.get("data_conclusao"), errors="coerce"))
        ]
        if concluidas:
            data_criacao = pd.to_datetime(registro["data_criacao"], errors="coerce")
            data_final = max(
                pd.to_datetime(etapa["data_conclusao"], errors="coerce")
                for etapa in concluidas
            )
            if pd.notna(data_criacao) and pd.notna(data_final):
                lead_times.append((data_final - data_criacao).days)
        if _normalizar_status_visual(registro["status"]) == "IMPLEMENTADO" and concluidas:
            implementacoes.append(
                {
                    "Mês": max(
                        pd.to_datetime(etapa["data_conclusao"], errors="coerce")
                        for etapa in concluidas
                    ).to_period("M").strftime("%Y-%m")
                }
            )
        for etapa in concluidas:
            planejada = _formatar_data(etapa.get("data_planejada"))
            realizada = _formatar_data(etapa.get("data_conclusao"))
            if planejada is not None and realizada is not None:
                aderencias.append(realizada <= planejada)
    st.markdown("##### :material/timer: Prazo e tendência")
    media_lead = sum(lead_times) / len(lead_times) if lead_times else None
    media_aderencia = sum(aderencias) / len(aderencias) if aderencias else None
    kpis([
        {"icone": "⏳", "rotulo": "Lead time médio",
         "valor": f"{numero_br(media_lead)} dias" if media_lead is not None else "—",
         "contexto": f"{len(lead_times)} CN(s) com etapas concluídas"},
        {"icone": "🎯", "rotulo": "Aderência ao prazo",
         "valor": f"{numero_br(media_aderencia * 100)}%" if media_aderencia is not None else "—",
         "contexto": f"{len(aderencias)} etapa(s) concluída(s) com prazo",
         "progresso": media_aderencia,
         "tom": None if media_aderencia is None else "bom" if media_aderencia >= .8 else "atencao"},
        {"icone": "🚨", "rotulo": "Críticas atrasadas", "valor": indicadores["criticas_atrasadas"],
         "contexto": "criticidade Alta com status atrasado",
         "tom": "alerta" if indicadores["criticas_atrasadas"] else "bom"},
    ])
    if implementacoes:
        st.plotly_chart(
            _figura_por_mes(pd.DataFrame(implementacoes)["Mês"], "CNs implementadas por mês"),
            width="stretch", config=CONFIG_PLOTLY,
        )


def _dados_gantt_cns(dataframe: pd.DataFrame, ano: int) -> pd.DataFrame:
    tarefas: list[dict[str, Any]] = []
    etapa_ordem = {etapa: indice for indice, etapa in enumerate(ETAPAS_CN)}
    for registro in dataframe.to_dict("records"):
        etapas_por_nome = {
            etapa["etapa"]: etapa for etapa in registro.get("etapas") or []
        }
        criacao = _formatar_data(registro.get("data_criacao"))
        data_anterior = criacao
        for nome_etapa in ETAPAS_CN:
            etapa = etapas_por_nome.get(nome_etapa)
            if etapa is None:
                continue
            prazo = _formatar_data(etapa.get("data_planejada"))
            conclusao = _formatar_data(
                etapa.get("data_conclusao") or etapa.get("data_recebimento")
            )
            if prazo is not None:
                # No ano atual entram também as etapas ainda abertas de anos
                # anteriores: na virada do ano o atraso não some da tela.
                pendente_antiga = (
                    ano == date.today().year and prazo.year < ano and conclusao is None
                )
                if prazo.year == ano or pendente_antiga:
                    inicio = data_anterior or date(prazo.year, 1, 1)
                    if inicio >= prazo:
                        inicio = prazo - timedelta(days=1)
                    tarefas.append(
                        {
                            "CN": _formatar_identificador_cn(registro["numero_cn"]),
                            "Etapa": nome_etapa,
                            "Atividade": (
                                f"{_formatar_identificador_cn(registro['numero_cn'])}"
                                f" · {nome_etapa}"
                            ),
                            "Início": inicio,
                            "Prazo": prazo,
                            "Conclusão real": conclusao,
                            "Família": registro.get("familia") or "—",
                            "Responsável": etapa.get("responsavel_email") or "—",
                            "Status": etapa.get("status_calculado") or "PENDENTE",
                            "Ordem etapa": etapa_ordem.get(nome_etapa, 999),
                        }
                    )
                data_anterior = prazo
    colunas = (
        "CN",
        "Etapa",
        "Atividade",
        "Início",
        "Prazo",
        "Conclusão real",
        "Família",
        "Responsável",
        "Status",
        "Ordem etapa",
    )
    return pd.DataFrame(tarefas, columns=colunas).sort_values(
        ["CN", "Ordem etapa", "Prazo"],
        kind="stable",
        ignore_index=True,
    )


def _render_gantt_anual(dataframe: pd.DataFrame) -> None:
    if dataframe.empty:
        st.info("Cadastre uma CN com prazos planejados para montar o Gantt.")
        return

    anos_disponiveis: set[int] = set()
    for registro in dataframe.to_dict("records"):
        for etapa in registro.get("etapas") or []:
            prazo = _formatar_data(etapa.get("data_planejada"))
            if prazo is not None:
                anos_disponiveis.add(prazo.year)
    anos_disponiveis.add(date.today().year)
    anos = sorted(anos_disponiveis)
    ano_atual = date.today().year
    ano = st.selectbox(
        "Ano do cronograma",
        anos,
        index=anos.index(ano_atual) if ano_atual in anos else len(anos) - 1,
        key="gantt_cns_ano",
    )
    tarefas = _dados_gantt_cns(dataframe, ano)
    if tarefas.empty:
        st.info(f"Não há etapas com prazo planejado em {ano}.")
        return

    col_pesquisa, col_familia, col_etapa, col_status = st.columns(4)
    pesquisa = col_pesquisa.text_input(
        "Filtrar CN",
        placeholder="Digite o número da CN",
        key="gantt_cns_pesquisa",
    ).strip().casefold()
    familia = col_familia.selectbox(
        "Família",
        ["Todas", *sorted(tarefas["Família"].dropna().unique())],
        key="gantt_cns_familia",
    )
    etapa = col_etapa.selectbox(
        "Etapa",
        ["Todas", *[nome for nome in ETAPAS_CN if nome in set(tarefas["Etapa"])]],
        key="gantt_cns_etapa",
    )
    status_opcoes = ["Todos", "ATRASADO", "EM ANDAMENTO", "PENDENTE", "CONCLUÍDO"]
    status = col_status.selectbox(
        "Status das etapas",
        status_opcoes,
        format_func=lambda valor: (
            "Todos" if valor == "Todos" else formatar_status(valor)
        ),
        key="gantt_cns_status",
    )

    if pesquisa:
        tarefas = tarefas[
            tarefas["CN"].str.casefold().str.contains(pesquisa, regex=False)
        ]
    if familia != "Todas":
        tarefas = tarefas[tarefas["Família"] == familia]
    if etapa != "Todas":
        tarefas = tarefas[tarefas["Etapa"] == etapa]
    if status != "Todos":
        tarefas = tarefas[tarefas["Status"] == status]

    if tarefas.empty:
        st.info("Nenhuma etapa corresponde aos filtros selecionados.")
        return

    hoje = date.today()
    atrasadas = int((tarefas["Status"] == "ATRASADO").sum())
    proximos_30_dias = int(
        (
            tarefas["Conclusão real"].isna()
            & tarefas["Prazo"].between(hoje, hoje + timedelta(days=30))
        ).sum()
    )
    concluidas = int(tarefas["Conclusão real"].notna().sum())
    carga = carga_semanal(tarefas, hoje)
    pico = carga.loc[carga["Total"].idxmax()]
    kpis([
        {"icone": "📋", "rotulo": "CNs no período", "valor": int(tarefas["CN"].nunique()),
         "contexto": f"com prazo em {ano}"},
        {"icone": "🧩", "rotulo": "Etapas visíveis", "valor": len(tarefas),
         "contexto": f"{concluidas} concluída(s)",
         "progresso": concluidas / len(tarefas) if len(tarefas) else 0, "tom": "bom"},
        {"icone": "📈", "rotulo": "Pico de acúmulo", "valor": int(pico["Total"]),
         "contexto": f"abertas de {rotulo_semana(pico['Semana'])}",
         "dica": "Semana com mais etapas abertas ao mesmo tempo."},
        {"icone": "🔴", "rotulo": "Etapas atrasadas", "valor": atrasadas,
         "contexto": f"{atrasadas / len(tarefas):.0%} das visíveis" if len(tarefas) else "",
         "tom": "alerta" if atrasadas else None},
        {"icone": "📅", "rotulo": "Prazo em 30 dias", "valor": proximos_30_dias,
         "contexto": "etapas abertas vencendo",
         "tom": "atencao" if proximos_30_dias else None},
    ])
    cns = resumo_cns(tarefas, hoje)
    grupos = {"Em aberto": cns[cns["Aberta"]], "Concluídas": cns[~cns["Aberta"]], "Todas": cns}
    escolha = st.pills(
        "CNs exibidas", list(grupos), default="Em aberto", key="gantt_cns_grupo",
        label_visibility="collapsed", format_func=lambda g: f"{g} · {len(grupos[g])}",
    ) or "Todas"
    exibidas = grupos[escolha]
    semana_clicada = cn_clicada = None
    if exibidas.empty:
        st.info(f"Nenhuma CN em “{escolha}” para estes filtros.")
    else:
        if len(exibidas) > MAX_CNS:
            st.caption(f"Mostrando as {MAX_CNS} CNs mais atrasadas de {len(exibidas)}. "
                       "Use os filtros para ver as demais.")
            exibidas = exibidas.head(MAX_CNS)
        semana_clicada, cn_clicada = _grafico_gantt(tarefas, exibidas, carga, hoje)
        st.caption(
            "O gráfico de cima conta as etapas abertas em cada semana, de todas as CNs dos "
            "filtros, inclusive as já concluídas; depois de hoje, só o planejado. Embaixo, cada "
            "linha é uma CN (etapas concluídas/total). Clique numa semana ou numa CN para "
            "detalhar."
        )

    col_semana, col_cn = st.columns(2)
    semana = col_semana.selectbox(
        "Detalhar uma semana", [None, *reversed(carga["Semana"].tolist())],
        format_func=lambda s: "—" if s is None else rotulo_semana(s), key="gantt_cns_semana",
    ) or semana_clicada
    cn = col_cn.selectbox(
        "Abrir o cronograma de uma CN", [None, *sorted(cns["CN"])],
        format_func=lambda n: n or "—", key="gantt_cns_detalhe",
    ) or cn_clicada
    if cn in set(cns["CN"]):
        st.plotly_chart(figura_cn(tarefas[tarefas["CN"] == cn], cn, hoje), width="stretch",
                        config=CONFIG_PLOTLY, key="gantt_cns_fig_cn")
    if semana is not None:
        _tabela_semana_gantt(tarefas, semana, hoje)
        return
    base = tarefas[tarefas["CN"] == cn] if cn in set(cns["CN"]) else (
        tarefas[tarefas["CN"].isin(grupos[escolha]["CN"])])
    tabela = base.copy()

    def calcular_dias_atraso(linha: pd.Series) -> int:
        conclusao = linha["Conclusão real"]
        if not pd.isna(conclusao):
            return max(0, (conclusao - linha["Prazo"]).days)
        if linha["Prazo"] < hoje:
            return (hoje - linha["Prazo"]).days
        return 0

    if tabela.empty:
        return
    tabela["Dias de atraso"] = tabela.apply(calcular_dias_atraso, axis=1)
    # Ordena antes de escolher as colunas: "Ordem etapa" não é exibida.
    tabela = tabela.sort_values(["CN", "Ordem etapa", "Prazo"])
    st.dataframe(
        tabela[
            [
                "CN", "Etapa", "Família", "Responsável", "Status",
                "Início", "Prazo", "Conclusão real", "Dias de atraso",
            ]
        ],
        width="stretch",
        hide_index=True,
        column_config=_DATAS_GANTT,
    )


_DATAS_GANTT = {
    coluna: st.column_config.DateColumn(format="DD/MM/YYYY")
    for coluna in ("Início", "Prazo", "Conclusão real")
}


def _grafico_gantt(tarefas: pd.DataFrame, exibidas: pd.DataFrame, carga: pd.DataFrame,
                   hoje: date) -> tuple[date | None, str | None]:
    """Desenha o gráfico e devolve a semana ou a CN clicada."""
    evento = st.plotly_chart(
        figura_gantt(tarefas, exibidas, carga, hoje), width="stretch", config=CONFIG_PLOTLY,
        on_select="rerun", selection_mode="points", key="gantt_cns_fig",
    )
    try:
        pontos = evento["selection"]["points"]
    except (KeyError, TypeError):
        return None, None
    for ponto in pontos:
        dados = list(ponto.get("customdata") or [])
        if len(dados) >= 2 and dados[0] == "semana":
            return date.fromisoformat(dados[1]), None
        if len(dados) >= 2 and dados[0] == "cn":
            return None, dados[1]
    return None, None


def _tabela_semana_gantt(tarefas: pd.DataFrame, semana: date, hoje: date) -> None:
    abertas = etapas_da_semana(tarefas, semana, hoje)
    st.markdown(f"##### :material/push_pin: {len(abertas)} etapa(s) aberta(s) de {rotulo_semana(semana)}")
    if abertas.empty:
        return
    por_etapa = abertas["Etapa"].value_counts().head(3)
    por_pessoa = abertas["Responsável"].value_counts().head(3)
    st.caption(
        "Mais acumuladas: " + ", ".join(f"{e} ({n})" for e, n in por_etapa.items())
        + " · Responsáveis com mais etapas: "
        + ", ".join(f"{p} ({n})" for p, n in por_pessoa.items())
    )
    abertas["Situação na semana"] = abertas["Em atraso"].map({True: "Em atraso",
                                                              False: "No prazo"})
    st.dataframe(
        colorir(abertas[["CN", "Etapa", "Situação na semana", "Responsável", "Família",
                         "Prazo", "Conclusão real"]], {"Situação na semana": COR_SITUACAO}),
        width="stretch", hide_index=True, column_config=_DATAS_GANTT,
    )


def _filtrar_cns(dataframe: pd.DataFrame) -> pd.DataFrame:
    if dataframe.empty:
        return dataframe
    st.subheader("Localizar CN")
    pesquisa = st.text_input(
        "Pesquisa inteligente",
        placeholder="Número, descrição, família, responsável, resumo ou observação",
        key="pesquisa_inteligente_cns",
    ).strip().casefold()
    filtrado = dataframe
    if pesquisa:
        searchable = (
            "numero_cn",
            "codigo_cn",
            "familia",
            "descricao",
            "responsavel_email",
            "resumo_modificacao",
            "observacao",
            "criticidade",
        )
        mascara = pd.Series(False, index=filtrado.index)
        for campo in searchable:
            mascara |= filtrado[campo].fillna("").astype(str).str.casefold().str.contains(
                pesquisa, regex=False
            )
        mascara |= filtrado["status"].map(_normalizar_status_visual).str.casefold().str.contains(
            pesquisa, regex=False
        )
        identificadores = filtrado["numero_cn"].map(
            _formatar_identificador_cn
        ).str.casefold()
        mascara |= identificadores.str.contains(pesquisa, regex=False)
        filtrado = filtrado[mascara]

    controles = st.columns(3)
    numero = controles[0].text_input(
        "Número CN",
        placeholder="Ex.: 125",
        key="filtro_numero_cns",
    ).strip().casefold().replace("cn #", "").lstrip("0")
    if numero:
        filtrado = filtrado[
            filtrado["numero_cn"].map(
                lambda valor: _valor_texto(valor).casefold().replace("cn #", "").lstrip("0")
            ).str.contains(numero, regex=False)
        ]
    for controle, rotulo, campo, chave in (
        (controles[1], "Família", "familia", "filtro_cns_familia"),
        (controles[2], "Descrição", "descricao", "filtro_cns_descricao"),
    ):
        valores = sorted(dataframe[campo].dropna().astype(str).unique())
        escolhido = controle.selectbox(
            rotulo, ["Todas", *valores], key=chave
        )
        if escolhido != "Todas":
            filtrado = filtrado[filtrado[campo].astype(str) == escolhido]
    controles = st.columns(3)
    status = controles[0].selectbox(
        "Status",
        ["Todos", "PROGRAMADO", "IMPLEMENTADO", "ATRASADO"],
        format_func=lambda valor: (
            "Todos" if valor == "Todos" else formatar_status(valor)
        ),
        key="filtro_cns_status",
    )
    if status != "Todos":
        filtrado = filtrado[
            filtrado["status"].map(_normalizar_status_visual) == status
        ]
    responsaveis = sorted(dataframe["responsavel_email"].dropna().astype(str).unique())
    responsavel = controles[1].selectbox(
        "Responsável",
        ["Todos", *responsaveis],
        key="filtro_cns_responsavel",
    )
    if responsavel != "Todos":
        filtrado = filtrado[filtrado["responsavel_email"] == responsavel]
    criticidades = sorted(dataframe["criticidade"].dropna().astype(str).unique())
    criticidade = controles[2].selectbox(
        "Criticidade",
        ["Todas", *criticidades],
        key="filtro_cns_criticidade",
    )
    if criticidade != "Todas":
        filtrado = filtrado[filtrado["criticidade"] == criticidade]
    return filtrado


def _dataframe_exibicao(dataframe: pd.DataFrame) -> pd.DataFrame:
    responsaveis = st.session_state.get("_responsaveis_cns_nomes", {})
    return pd.DataFrame(
        {
            "Número CN": dataframe["numero_cn"].map(_formatar_identificador_cn),
            "Descrição": dataframe["descricao"],
            "Família": dataframe["familia"],
            "Status": dataframe["status"].map(
                lambda valor: formatar_status(_normalizar_status_visual(valor))
            ),
            "Responsável": dataframe["responsavel_email"].map(
                lambda email: responsaveis.get(email, email)
            ),
            "Criticidade": dataframe["criticidade"],
        },
        index=dataframe.index,
    )


def _referencias_para_familia(
    linhas: list[dict[str, Any]],
    familia: str,
) -> list[dict[str, Any]]:
    return [
        linha
        for linha in linhas
        if linha["familia"] in {familia, FAMILIA_REFERENCIA_GLOBAL}
    ]


def _codigo_linha_para_familia(
    linhas: list[dict[str, Any]],
    familia: str,
    descricao: str,
) -> str:
    linha_especifica = next(
        (
            linha["codigo_linha"]
            for linha in linhas
            if linha["familia"] == familia and linha["descricao"] == descricao
        ),
        None,
    )
    if linha_especifica is not None:
        return linha_especifica
    return next(
        (
            linha["codigo_linha"]
            for linha in linhas
            if linha["familia"] == FAMILIA_REFERENCIA_GLOBAL
            and linha["descricao"] == descricao
        ),
        "",
    )


def _tela_cadastro(
    usuario: dict[str, Any],
    responsaveis: pd.DataFrame,
    referencias: dict[str, Any],
) -> None:
    st.subheader("Criar nova CN")
    if responsaveis.empty:
        st.warning("Cadastre um responsável ativo antes de criar uma CN.")
        return
    opcoes_resp = {
        f"{linha.usuario} · {linha.email} · {linha.setor}": linha.email
        for linha in responsaveis.itertuples(index=False)
    }
    linhas_validas = [
        linha
        for linha in referencias["linhas"]
        if linha["familia"] and linha["descricao"]
    ]
    familias = sorted(
        {
            linha["familia"]
            for linha in linhas_validas
            if linha["familia"] != FAMILIA_REFERENCIA_GLOBAL
        }
    )
    if not familias:
        st.info(
            "Cadastre Família e Descrição em Administração ou atualize esses "
            "cadastros pela importação da planilha antes de criar uma CN."
        )
        return
    familia_col, descricao_col = st.columns(2)
    familia = familia_col.selectbox(
        "Família *",
        familias,
        key="nova_cn_familia",
    )
    linhas_familia = _referencias_para_familia(linhas_validas, familia)
    descricoes = sorted({linha["descricao"] for linha in linhas_familia})
    descricao = descricao_col.selectbox(
        "Descrição *",
        descricoes,
        key="nova_cn_descricao",
    )
    codigo_linha = _codigo_linha_para_familia(
        linhas_familia,
        familia,
        descricao,
    )
    with st.form("form_cadastro_cn", clear_on_submit=True):
        c1, c2, c3 = st.columns(3)
        numero = c1.text_input("Número CN *")
        codigo = c2.text_input("Código CN *")
        c2.text_input(
            "Código Linha (automático)",
            value=codigo_linha,
            disabled=True,
            help="Derivado da descrição selecionada no cadastro mestre.",
        )
        responsavel_label = c3.selectbox("Responsável *", list(opcoes_resp))
        resumo = st.text_area("Resumo da Modificação")
        observacao = st.text_area("Observação")
        criticidade = st.selectbox("Criticidade", CRITICIDADES, index=1)
        st.caption("Informe somente prazos. A conclusão real deve ser registrada separadamente no acompanhamento.")
        etapas: dict[str, dict[str, Any]] = {}
        with st.expander("Prazos das etapas"):
            for etapa in ETAPAS_CN:
                d1, d2 = st.columns([1, 2])
                prazo = d1.date_input(
                    f"{etapa} — prazo (opcional)",
                    value=None,
                    key=f"novo_prazo_{etapa}",
                )
                responsavel_etapa = d2.selectbox(
                    f"Responsável — {etapa}",
                    list(opcoes_resp),
                    key=f"novo_responsavel_{etapa}",
                )
                etapas[etapa] = {
                    "data_planejada": prazo,
                    "responsavel_email": opcoes_resp[responsavel_etapa],
                }
        enviado = st.form_submit_button("Criar CN", type="primary")
    if enviado:
        dados = {
            "numero_cn": numero,
            "codigo_cn": codigo,
            "familia": familia,
            "descricao": descricao,
            "codigo_linha": codigo_linha,
            "responsavel_email": opcoes_resp[responsavel_label],
            "resumo_modificacao": resumo,
            "observacao": observacao,
            "criticidade": criticidade,
        }
        try:
            criar_cn(dados, etapas, usuario["email"])
        except (ValueError, SQLAlchemyError, PermissionError) as erro:
            exibir_erro_operacao(
                logger,
                "Falha ao cadastrar CN.",
                "Não foi possível cadastrar a CN",
                erro,
            )
        else:
            st.success("CN criada. Uma notificação de confirmação foi enviada ao responsável.")
            recarregar()


def _tela_importacao(usuario: dict[str, Any], responsaveis: pd.DataFrame) -> None:
    st.subheader("Importar planilha de CN's")
    arquivo = st.file_uploader(
        "Selecione a planilha Controle de CN's 2026 (.xlsm ou .xlsx)",
        type=["xlsm", "xlsx"],
        max_upload_size=MAX_SPREADSHEET_FILE_MB,
        key="importar_planilha_cns",
    )
    if arquivo is None:
        st.info("Serão importados dados a partir da linha 3 da aba CONTROLE DE CN'S 2026.")
        return
    try:
        registros, alertas = analisar_planilha_cns(arquivo.getvalue())
    except (ValueError, OSError) as erro:
        st.error(str(erro))
        return
    try:
        salvar_referencias_cns(
            st.session_state["_referencias_cns"],
            usuario["email"],
            motivo=MOTIVO_IMPORTACAO_REFERENCIAS,
        )
    except (PermissionError, SQLAlchemyError, ValueError) as erro:
        exibir_erro_operacao(
            logger,
            "Falha ao salvar listas de referência da planilha CN.",
            "Não foi possível salvar as listas de Família e Descrição",
            erro,
        )
        return
    st.success(
        "Cadastros mestres atualizados no banco e disponíveis para os usuários "
        "autorizados, mesmo sem importar as CNs."
    )
    if responsaveis.empty:
        st.warning("Cadastre pelo menos um responsável antes de importar.")
        return
    opcoes_resp = {
        f"{linha.usuario} · {linha.email} · {linha.setor}": linha.email
        for linha in responsaveis.itertuples(index=False)
    }
    st.caption(
        f"{len(registros)} registro(s) válido(s) encontrados. "
        "As datas serão tratadas exclusivamente como prazos; nenhuma etapa será marcada como concluída pela planilha."
    )
    if alertas:
        st.warning(f"{len(alertas)} célula(s) com data inválida ou múltiplas datas. Os detalhes serão registrados na auditoria.")
        st.dataframe(
            pd.DataFrame(alertas).rename(
                columns={"numero_cn": "CN", "coluna": "Coluna", "linha": "Linha", "detalhe": "Detalhe"}
            ),
            hide_index=True,
            width="stretch",
        )
    responsavel_label = st.selectbox(
        "Responsável inicial para CNs importadas",
        list(opcoes_resp),
        key="responsavel_importacao_cns",
    )
    if st.button("Importar CNs", type="primary", key="botao_importar_cns"):
        responsavel = opcoes_resp[responsavel_label]
        for registro in registros:
            registro["responsavel_email"] = responsavel
        try:
            resultado = importar_cns(registros, usuario["email"])
            for alerta in alertas:
                registrar_alerta_importacao(
                    usuario["email"],
                    alerta["numero_cn"],
                    alerta["coluna"],
                    alerta["linha"],
                    alerta["detalhe"],
                )
        except (ValueError, SQLAlchemyError, PermissionError) as erro:
            exibir_erro_operacao(
                logger,
                "Falha ao importar planilha de CN's.",
                "Não foi possível importar a planilha",
                erro,
            )
        else:
            st.success(
                f"Importação concluída: {resultado['novas']} nova(s), "
                f"{resultado['restauradas']} arquivada(s) restaurada(s), "
                f"{resultado['duplicadas']} já existente(s) ignorada(s). "
                f"{len(alertas)} alerta(s) de célula auditado(s)."
            )


def _tela_backup_cns(usuario: dict[str, Any]) -> None:
    st.subheader("Backup CN")
    st.caption(
        "Os backups são salvos no banco compartilhado e incluem CNs, etapas, "
        "confirmações e notificações. Usuários, responsáveis, cadastros mestres "
        "e auditoria não são removidos."
    )
    if st.button(
        "Gerar backup agora",
        type="primary",
        key="gerar_backup_cns",
    ):
        try:
            resultado = criar_backup_cns(usuario["email"])
        except (PermissionError, SQLAlchemyError) as erro:
            exibir_erro_operacao(
                logger,
                "Falha ao gerar backup da base CN.",
                "Não foi possível gerar o backup",
                erro,
            )
        else:
            st.success(
                f"Backup #{resultado['id']} criado com "
                f"{resultado['quantidade_cns']} CN(s)."
            )
            st.download_button(
                "Baixar backup JSON",
                resultado["conteudo"],
                f"backup_cns_{resultado['id']}.json",
                "application/json",
                key=f"baixar_backup_cns_{resultado['id']}",
            )
    try:
        backups = listar_backups_cns(usuario["email"])
    except (PermissionError, SQLAlchemyError) as erro:
        exibir_erro_operacao(
            logger,
            "Falha ao listar backups CN.",
            "Não foi possível listar os backups",
            erro,
        )
        return
    if backups.empty:
        st.info("Ainda não há backups de CN.")
        return
    st.dataframe(backups, hide_index=True, width="stretch")
    ids_backups = backups["id"].astype(int).tolist()
    backup_id = st.selectbox(
        "Backup para baixar",
        ids_backups,
        format_func=lambda item: f"Backup #{item}",
        key="selecionar_backup_cns",
    )
    try:
        conteudo = baixar_backup_cns(backup_id, usuario["email"])
    except (PermissionError, SQLAlchemyError, ValueError) as erro:
        exibir_erro_operacao(
            logger,
            "Falha ao carregar backup CN para download.",
            "Não foi possível carregar o backup",
            erro,
        )
    else:
        st.download_button(
            "Baixar backup selecionado",
            conteudo,
            f"backup_cns_{backup_id}.json",
            "application/json",
            key=f"download_backup_selecionado_cns_{backup_id}",
        )


def _tela_arquivar_todas_cns(usuario: dict[str, Any]) -> None:
    st.subheader("Arquivar todas as CNs")
    st.warning(
        "Gera um backup e arquiva todas as CNs ativas. Nada é apagado: as CNs "
        "saem das telas operacionais, mas etapas, confirmações, notificações e "
        "auditoria são preservadas, e cada CN pode ser restaurada em "
        "\"CNs arquivadas\" ou pela reimportação da planilha."
    )
    motivo = _campo_motivo("motivo_arquivar_todas_cns")
    st.caption("Digite exatamente: ARQUIVAR DADOS CN")
    confirmacao = st.text_input(
        "Confirmação",
        key="confirmacao_arquivamento_total_cns",
    )
    if st.button(
        "Gerar backup e arquivar todas as CNs",
        type="secondary",
        disabled=confirmacao != "ARQUIVAR DADOS CN" or not _motivo_valido(motivo),
        key="arquivar_todas_cns",
    ):
        try:
            resultado = arquivar_todas_cns(usuario["email"], motivo)
            conteudo_backup = baixar_backup_cns(
                resultado["backup_id"],
                usuario["email"],
            )
        except (PermissionError, SQLAlchemyError, ValueError) as erro:
            exibir_erro_operacao(
                logger,
                "Falha ao arquivar a base CN.",
                "Não foi possível concluir o arquivamento",
                erro,
            )
        else:
            st.success(
                f"Backup #{resultado['backup_id']} concluído. "
                f"{resultado['cns_arquivadas']} CN(s) arquivada(s)."
            )
            st.download_button(
                "Baixar backup anterior ao arquivamento",
                conteudo_backup,
                f"backup_cns_{resultado['backup_id']}.json",
                "application/json",
                key=f"download_backup_arquivamento_cns_{resultado['backup_id']}",
            )


def _tela_reimportar_base_cns(
    usuario: dict[str, Any],
    responsaveis: pd.DataFrame,
) -> None:
    st.subheader("Reimportar Base CN")
    st.caption(
        "Valida a planilha primeiro; em seguida, gera backup e sincroniza a "
        "base numa única transação: CNs novas são criadas, as existentes têm "
        "dados e prazos atualizados (conclusões e confirmações são mantidas), "
        "as arquivadas que voltarem na planilha são restauradas e as CNs ativas "
        "ausentes da planilha são arquivadas — nada é apagado."
    )
    arquivo = st.file_uploader(
        "Planilha base de CN's (.xlsm ou .xlsx)",
        type=["xlsm", "xlsx"],
        max_upload_size=MAX_SPREADSHEET_FILE_MB,
        key="reimportar_base_planilha_cns",
    )
    if arquivo is None:
        st.info("A base atual permanecerá intacta até a confirmação da reimportação.")
        return
    try:
        registros, alertas = analisar_planilha_cns(arquivo.getvalue())
    except (ValueError, OSError) as erro:
        st.error(str(erro))
        return
    if responsaveis.empty:
        st.warning("Cadastre ao menos um responsável ativo antes de reimportar.")
        return
    opcoes_resp = {
        f"{linha.usuario} · {linha.email} · {linha.setor}": linha.email
        for linha in responsaveis.itertuples(index=False)
    }
    st.caption(f"{len(registros)} registro(s) válido(s) encontrados.")
    if alertas:
        st.warning(
            f"{len(alertas)} alerta(s) de data serão registrados após a importação."
        )
    responsavel_label = st.selectbox(
        "Responsável inicial para a nova base",
        list(opcoes_resp),
        key="responsavel_reimportacao_cns",
    )
    st.caption("Digite exatamente: REIMPORTAR BASE CN")
    confirmacao = st.text_input(
        "Confirmação",
        key="confirmacao_reimportacao_cns",
    )
    if st.button(
        "Gerar backup e reimportar base",
        type="primary",
        disabled=confirmacao != "REIMPORTAR BASE CN",
        key="confirmar_reimportacao_cns",
    ):
        responsavel = opcoes_resp[responsavel_label]
        for registro in registros:
            registro["responsavel_email"] = responsavel
        try:
            resultado = reimportar_base_cns(
                registros,
                usuario["email"],
                referencias=st.session_state["_referencias_cns"],
            )
            for alerta in alertas:
                registrar_alerta_importacao(
                    usuario["email"],
                    alerta["numero_cn"],
                    alerta["coluna"],
                    alerta["linha"],
                    alerta["detalhe"],
                )
        except (ValueError, SQLAlchemyError, PermissionError) as erro:
            exibir_erro_operacao(
                logger,
                "Falha ao reimportar a base CN.",
                "A reimportação falhou e a base CN anterior foi mantida",
                erro,
            )
        else:
            st.success(
                f"Backup #{resultado['backup_id']} criado; "
                f"{resultado['novas']} nova(s), "
                f"{resultado['atualizadas']} atualizada(s), "
                f"{resultado['restauradas']} restaurada(s), "
                f"{resultado['arquivadas']} arquivada(s) por ausência na planilha, "
                f"{resultado['duplicadas']} linha(s) duplicada(s) ignorada(s)."
            )
            recarregar()


def _tela_acompanhamento(
    usuario: dict[str, Any],
    responsaveis: pd.DataFrame,
    dataframe: pd.DataFrame,
) -> None:
    detalhe_id = st.session_state.get("_cn_detalhe_id")
    if detalhe_id is not None:
        encontrados = dataframe[dataframe["id"] == detalhe_id]
        if not encontrados.empty:
            _render_detalhe_cn(usuario, responsaveis, encontrados.iloc[0])
            return
        st.session_state.pop("_cn_detalhe_id", None)

    filtrado = _filtrar_cns(dataframe)
    if filtrado.empty:
        st.info("Nenhuma CN encontrada com os filtros informados.")
        return
    exibicao = _dataframe_exibicao(filtrado).reset_index(drop=True)
    st.caption(f"{len(filtrado)} CN(s). Selecione uma linha para abrir os detalhes.")
    nonce = int(st.session_state.get("_tabela_cns_nonce", 0))
    selecao = st.dataframe(
        colorir(exibicao, {"Status": COR_SITUACAO}),
        hide_index=True,
        width="stretch",
        height=min(520, 42 + 38 * min(len(exibicao), 12)),
        on_select="rerun",
        selection_mode="single-row",
        key=f"tabela_acompanhamento_cns_{nonce}",
        column_config={
            "Número CN": st.column_config.TextColumn("CN", width="small"),
            "Descrição": st.column_config.TextColumn("Descrição", width="large"),
            "Família": st.column_config.TextColumn("Família", width="medium"),
            "Status": st.column_config.TextColumn("Status", width="medium"),
            "Responsável": st.column_config.TextColumn("Responsável", width="medium"),
            "Criticidade": st.column_config.TextColumn("Criticidade", width="small"),
        },
    )
    linhas_selecionadas = selecao.selection.rows
    if linhas_selecionadas:
        selecionado = filtrado.iloc[int(linhas_selecionadas[0])]
        st.session_state["_cn_detalhe_id"] = int(selecionado["id"])
        recarregar()


def _render_detalhe_cn(
    usuario: dict[str, Any],
    responsaveis: pd.DataFrame,
    registro: pd.Series,
) -> None:
    mapa_nomes = st.session_state.get("_responsaveis_cns_nomes", {})
    botao_voltar, _ = st.columns([1, 5])
    if botao_voltar.button("Voltar à lista", key="voltar_lista_detalhe_cn",
                                icon=":material/arrow_back:"):
        st.session_state.pop("_cn_detalhe_id", None)
        st.session_state["_tabela_cns_nonce"] = (
            int(st.session_state.get("_tabela_cns_nonce", 0)) + 1
        )
        recarregar()

    numero = _formatar_identificador_cn(registro["numero_cn"])
    st.title(numero)
    st.subheader(str(registro["descricao"]))
    st.caption(f"Código interno: {registro['codigo_cn']}")
    st.caption(str(registro.get("resumo_modificacao") or ""))
    if registro.get("observacao"):
        with st.expander("Observação"):
            st.write(registro["observacao"])
    responsavel = mapa_nomes.get(
        registro["responsavel_email"], registro["responsavel_email"]
    )
    data_criacao = _formatar_data(registro["data_criacao"])
    data_criacao_rotulo = (
        data_criacao.strftime("%d/%m/%Y") if data_criacao else "—"
    )
    etapas = sorted(
        registro["etapas"] or [],
        key=lambda etapa: (
            ETAPAS_CN.index(etapa["etapa"])
            if etapa["etapa"] in ETAPAS_CN
            else len(ETAPAS_CN)
        ),
    )
    recebimentos_confirmados = sum(
        bool(etapa.get("data_recebimento")) for etapa in etapas
    )
    metadados = (
        ("Família", registro["familia"]),
        ("Responsável", responsavel),
        ("Data de criação", data_criacao_rotulo),
        ("Status geral", _normalizar_status_visual(registro["status"])),
        ("Criticidade", registro["criticidade"]),
        (
            "Recebimentos das etapas",
            f"{recebimentos_confirmados} de {len(etapas)} confirmados",
        ),
    )
    colunas = st.columns(len(metadados))
    for coluna, (titulo, valor) in zip(colunas, metadados):
        with coluna.container(border=True):
            st.caption(titulo)
            st.markdown(f"**{valor}**")

    concluidas = sum(
        etapa["status_calculado"] == "CONCLUÍDO" for etapa in etapas
    )
    atrasadas = sum(etapa["status_calculado"] == "ATRASADO" for etapa in etapas)
    pendentes = sum(etapa["status_calculado"] == "PENDENTE" for etapa in etapas)
    em_andamento = sum(
        etapa["status_calculado"] == "EM ANDAMENTO" for etapa in etapas
    )
    total_etapas = len(etapas)
    percentual = concluidas / total_etapas if total_etapas else 0.0
    st.subheader("Progresso das etapas")
    st.progress(
        percentual,
        text=f"{percentual:.0%} · {concluidas} de {total_etapas} etapas concluídas",
    )
    resumo_etapas = st.columns(4)
    for coluna, rotulo, valor in zip(
        resumo_etapas,
        ("Concluídas", "Pendentes", "Em andamento", "Atrasadas"),
        (concluidas, pendentes, em_andamento, atrasadas),
    ):
        coluna.metric(rotulo, valor)

    st.subheader("Etapas")
    responsaveis_por_email = {
        str(linha.email): str(linha.usuario)
        for linha in responsaveis.itertuples(index=False)
    }
    colunas_etapas = st.columns(2)
    hoje = date.today()
    for indice, etapa in enumerate(etapas):
        coluna = colunas_etapas[indice % 2]
        with coluna.container(border=True):
            status_etapa = etapa["status_calculado"]
            prazo = _formatar_data(etapa.get("data_planejada"))
            conclusao = _formatar_data(etapa.get("data_conclusao"))
            if status_etapa == "CONCLUÍDO":
                icone = ":green[:material/check_circle:]"
                rotulo_status = "Concluído"
            elif status_etapa == "ATRASADO":
                icone = ":red[:material/error:]"
                rotulo_status = "Atrasado"
            elif status_etapa == "PENDENTE":
                icone = ":gray[:material/radio_button_unchecked:]"
                rotulo_status = "Não iniciado"
            elif prazo is not None and 0 <= (prazo - hoje).days <= 7:
                icone = ":orange[:material/schedule:]"
                rotulo_status = "Próximo do vencimento"
            else:
                icone = ":blue[:material/pending:]"
                rotulo_status = "Em andamento"
            st.markdown(f"**{icone} {etapa['etapa']}**")
            st.caption(rotulo_status)
            st.write(f"Prazo: {prazo.strftime('%d/%m/%Y') if prazo else 'Não definido'}")
            if conclusao:
                st.write(f"Conclusão: {conclusao.strftime('%d/%m/%Y')}")
            if status_etapa == "ATRASADO" and prazo:
                st.error(f"Atrasado há {(hoje - prazo).days} dia(s)")
            elif status_etapa == "EM ANDAMENTO" and prazo is not None:
                dias_restantes = (prazo - hoje).days
                if 0 <= dias_restantes <= 7:
                    st.warning(
                        "Vence hoje"
                        if dias_restantes == 0
                        else f"Vence em {dias_restantes} dia(s)"
                    )
            st.write(
                "Responsável: "
                + responsaveis_por_email.get(
                    str(etapa["responsavel_email"]),
                    str(etapa["responsavel_email"]),
                )
            )
            recebida_em = _formatar_data(etapa.get("data_recebimento"))
            if recebida_em:
                nome_recebedor = responsaveis_por_email.get(
                    str(etapa.get("recebido_por") or ""),
                    str(etapa.get("recebido_por") or ""),
                )
                st.success(
                    f"Recebimento confirmado em {recebida_em:%d/%m/%Y}"
                    + (f" por {nome_recebedor}" if nome_recebedor else "")
                )
            else:
                responsavel_etapa = str(etapa["responsavel_email"])
                pode_confirmar = (
                    responsavel_etapa.casefold() == usuario["email"].casefold()
                    or usuario["perfil"] in PAPEIS_AUDITORIA
                )
                if pode_confirmar and st.button(
                    "Confirmar recebimento",
                    icon=":material/task_alt:",
                    type="primary",
                    key=f"confirmar_etapa_{registro['id']}_{etapa['id']}",
                    width="stretch",
                ):
                    try:
                        confirmar_recebimento_etapa(
                            int(registro["id"]),
                            etapa["etapa"],
                            usuario["email"],
                        )
                    except (ValueError, PermissionError, SQLAlchemyError) as erro:
                        logger.exception(
                            "Falha ao confirmar recebimento da etapa da CN."
                        )
                        st.error(mensagem_erro_operacao("Não foi possível confirmar o recebimento", erro))
                    else:
                        recarregar()
                else:
                    st.caption("Recebimento pendente do responsável da etapa.")

    if responsaveis.empty:
        return
    labels = {
        f"{linha.usuario} · {linha.email}": linha.email
        for linha in responsaveis.itertuples(index=False)
    }
    emails_responsaveis = list(labels.values())
    with st.expander("Atualizar etapa"):
        etapa_selecionada = st.selectbox(
            "Etapa",
            ETAPAS_CN,
            key=f"etapa_editar_{registro['id']}",
        )
        etapa_atual = next(
            (etapa for etapa in etapas if etapa["etapa"] == etapa_selecionada), {}
        )
        prazo_atual = _formatar_data(etapa_atual.get("data_planejada"))
        conclusao_atual = _formatar_data(etapa_atual.get("data_conclusao"))
        atual_email = str(etapa_atual.get("responsavel_email", ""))
        idx_email = (
            emails_responsaveis.index(atual_email)
            if atual_email in emails_responsaveis
            else 0
        )
        pode_editar = (
            usuario["perfil"] in PAPEIS_AUDITORIA
            or atual_email.casefold() == usuario["email"].casefold()
        )
        if pode_editar:
            with st.form(f"editar_etapa_cn_{registro['id']}"):
                p1, p2, p3 = st.columns(3)
                prazo_novo = p1.date_input(
                    "Data planejada (prazo)",
                    value=prazo_atual,
                    key=f"prazo_editar_{registro['id']}_{etapa_selecionada}",
                )
                conclusao_nova = p2.date_input(
                    "Data real de conclusão",
                    value=conclusao_atual,
                    key=f"conclusao_editar_{registro['id']}_{etapa_selecionada}",
                )
                responsavel_novo = p3.selectbox(
                    "Responsável pela etapa",
                    emails_responsaveis,
                    index=idx_email,
                    format_func=lambda email: next(
                        (nome for nome, valor in labels.items() if valor == email),
                        email,
                    ),
                    key=f"responsavel_editar_{registro['id']}_{etapa_selecionada}",
                )
                motivo_etapa = st.text_input(
                    "Motivo (obrigatório ao alterar um valor já preenchido)",
                    key=f"motivo_etapa_{registro['id']}_{etapa_selecionada}",
                )
                salvar_etapa = st.form_submit_button("Salvar etapa")
            if salvar_etapa:
                try:
                    atualizar_etapa(
                        int(registro["id"]),
                        etapa_selecionada,
                        prazo_novo,
                        conclusao_nova,
                        responsavel_novo,
                        usuario["email"],
                        motivo=motivo_etapa,
                    )
                except (ValueError, SQLAlchemyError, PermissionError) as erro:
                    exibir_erro_operacao(
                        logger,
                        "Falha ao atualizar etapa da CN.",
                        "Não foi possível atualizar a etapa",
                        erro,
                    )
                else:
                    st.success("Etapa atualizada.")
                    recarregar()
        else:
            st.info(
                "Somente o responsável designado ou os perfis ADMIN/QUALIDADE "
                "podem editar esta etapa."
            )

    if usuario["perfil"] in PAPEIS_AUDITORIA:
        with st.expander("Editar dados gerais da CN"):
            responsavel_map = {
                f"{linha.usuario} · {linha.email}": linha.email
                for linha in responsaveis.itertuples(index=False)
            }
            rotulos_resp = list(responsavel_map)
            atual_resp = str(registro["responsavel_email"])
            atual_idx = next(
                (
                    index
                    for index, label in enumerate(rotulos_resp)
                    if responsavel_map[label] == atual_resp
                ),
                0,
            )
            with st.form(f"editar_dados_cn_{registro['id']}"):
                familia = st.text_input("Família", value=registro["familia"])
                descricao = st.text_input("Descrição", value=registro["descricao"])
                st.text_input(
                    "Código Linha",
                    value=registro["codigo_linha"],
                    disabled=True,
                )
                codigo_cn = st.text_input(
                    "Código interno", value=registro["codigo_cn"]
                )
                resumo = st.text_area(
                    "Resumo da Modificação",
                    value=registro["resumo_modificacao"],
                )
                observacao = st.text_area(
                    "Observação", value=registro["observacao"]
                )
                responsavel_label = st.selectbox(
                    "Responsável",
                    rotulos_resp,
                    index=atual_idx,
                    key=f"responsavel_geral_cn_{registro['id']}",
                )
                criticidade = st.selectbox(
                    "Criticidade",
                    CRITICIDADES,
                    index=CRITICIDADES.index(registro["criticidade"]),
                    key=f"criticidade_cn_{registro['id']}",
                )
                motivo_dados = st.text_input(
                    "Motivo da alteração (obrigatório)",
                    key=f"motivo_dados_cn_{registro['id']}",
                )
                salvar_dados = st.form_submit_button("Salvar dados da CN")
            if salvar_dados:
                try:
                    referencias = carregar_referencias_cns()
                    linha_automatica = next(
                        (
                            linha["codigo_linha"]
                            for linha in referencias["linhas"]
                            if linha["familia"].casefold() == familia.casefold()
                            and linha["descricao"].casefold()
                            == descricao.casefold()
                        ),
                        registro["codigo_linha"],
                    )
                    atualizar_cn(
                        int(registro["id"]),
                        {
                            "familia": familia,
                            "descricao": descricao,
                            "codigo_linha": linha_automatica,
                            "codigo_cn": codigo_cn,
                            "resumo_modificacao": resumo,
                            "observacao": observacao,
                            "responsavel_email": responsavel_map[responsavel_label],
                            "criticidade": criticidade,
                        },
                        usuario["email"],
                        motivo=motivo_dados,
                    )
                except (ValueError, SQLAlchemyError, PermissionError) as erro:
                    exibir_erro_operacao(
                        logger,
                        "Falha ao editar dados gerais da CN.",
                        "Não foi possível atualizar a CN",
                        erro,
                    )
                else:
                    st.success("Dados da CN atualizados.")
                    recarregar()


def _tela_auditoria(
    usuario: dict[str, Any],
    somente_administrador: bool = False,
) -> None:
    if somente_administrador and usuario["perfil"] != "ADMIN":
        st.error("Somente o perfil ADMIN pode acessar a Administração CN's.")
        return
    if not somente_administrador and usuario["perfil"] not in PAPEIS_AUDITORIA:
        st.error("Seu perfil não tem permissão para acessar a Auditoria CN.")
        return
    st.subheader(":material/history: Auditoria CN")
    chave_paginacao = (
        "pagina_auditoria_cn_admin"
        if somente_administrador
        else "pagina_auditoria_cn"
    )
    filtro_cols = st.columns(4)
    busca_cn = filtro_cols[0].text_input(
        "CN",
        placeholder="Número ou código",
        key=f"{chave_paginacao}_busca_cn",
    ).strip()
    busca_usuario = filtro_cols[1].text_input(
        "Usuário",
        placeholder="E-mail ou nome",
        key=f"{chave_paginacao}_busca_usuario",
    ).strip()
    busca_campo = filtro_cols[2].text_input(
        "Campo",
        placeholder="Campo alterado",
        key=f"{chave_paginacao}_busca_campo",
    ).strip()
    busca_tipo = filtro_cols[3].text_input(
        "Tipo de alteração",
        placeholder="Ex.: alteração de datas",
        key=f"{chave_paginacao}_busca_tipo",
    ).strip()
    periodo = st.date_input(
        "Período",
        value=(date.today().replace(day=1), date.today()),
        key=f"{chave_paginacao}_periodo",
    )
    data_inicio = data_fim = None
    if isinstance(periodo, (tuple, list)) and len(periodo) == 2:
        data_inicio, data_fim = periodo
    estado_filtros = (
        busca_cn,
        busca_usuario,
        busca_campo,
        busca_tipo,
        data_inicio,
        data_fim,
    )
    chave_filtros = f"{chave_paginacao}_filtros_aplicados"
    if st.session_state.get(chave_filtros) != estado_filtros:
        st.session_state[chave_paginacao] = 1
        st.session_state[chave_filtros] = estado_filtros
    limite, deslocamento = parametros_paginacao(chave_paginacao)
    try:
        auditoria = (
            carregar_auditoria_administracao(
                usuario["email"],
                limite=limite,
                deslocamento=deslocamento,
                busca_cn=busca_cn,
                busca_usuario=busca_usuario,
                busca_campo=busca_campo,
                busca_tipo=busca_tipo,
                data_inicio=data_inicio,
                data_fim=data_fim,
            )
            if somente_administrador
            else carregar_auditoria(
                limite=limite,
                deslocamento=deslocamento,
                usuario=usuario["email"],
                busca_cn=busca_cn,
                busca_usuario=busca_usuario,
                busca_campo=busca_campo,
                busca_tipo=busca_tipo,
                data_inicio=data_inicio,
                data_fim=data_fim,
            )
        )
    except (SQLAlchemyError, PermissionError) as erro:
        exibir_erro_operacao(
            logger,
            "Falha ao consultar auditoria das CNs.",
            "Não foi possível carregar a auditoria",
            erro,
        )
        return
    auditoria, tem_proxima = separar_pagina(auditoria)
    auditoria["Data/Hora"] = auditoria["Data/Hora"].map(
        _formatar_data_hora_local
    )
    auditoria["Alteração"] = auditoria.apply(
        lambda linha: (
            f"{_valor_texto(linha['Valor Antigo']) or '—'}"
            f" → {_valor_texto(linha['Valor Novo']) or '—'}"
        ),
        axis=1,
    )
    contexto_exportacao: dict[str, Any] = {
        "Origem": "Auditoria CN",
        "Página": st.session_state[chave_paginacao],
        "Período": (
            f"{data_inicio.isoformat()} a {data_fim.isoformat()}"
            if data_inicio and data_fim
            else "Não aplicado"
        ),
        "CN": busca_cn or "Todas",
        "Usuário": busca_usuario or "Todos",
        "Campo": busca_campo or "Todos",
        "Tipo de alteração": busca_tipo or "Todos",
    }
    st.caption(
        "A auditoria registra quem alterou cada CN, quando, qual campo mudou "
        "e os valores anterior e atualizado. Os filtros são aplicados no banco."
    )
    if auditoria.empty:
        st.info("Não há alterações no período com os filtros selecionados.")
    else:
        st.dataframe(
            auditoria[
                [
                    "Data/Hora",
                    "Usuário",
                    "CN",
                    "Campo",
                    "Alteração",
                    "Tipo Alteração",
                    "Motivo",
                    "Detalhe",
                ]
            ],
            hide_index=True,
            width="stretch",
            column_config={
                "Alteração": st.column_config.TextColumn(
                    "Valor anterior → valor atualizado",
                    width="large",
                )
            },
        )
    exibir_controles_paginacao(chave_paginacao, tem_proxima)
    try:
        arquivo_excel = exportar_dataframe_excel(
            auditoria,
            "Auditoria CN",
            contexto_exportacao,
        )
        arquivo_csv = exportar_dataframe_csv(auditoria, contexto_exportacao)
    except (OSError, TypeError, ValueError) as erro:
        exibir_erro_operacao(
            logger,
            "Falha ao exportar auditoria das CNs.",
            "Não foi possível gerar os arquivos de exportação",
            erro,
        )
    else:
        e1, e2 = st.columns(2)
        e1.download_button(
            "Exportar Excel",
            arquivo_excel,
            "auditoria_cns.xlsx",
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            key="exportar_auditoria_cns_excel",
        )
        e2.download_button(
            "Exportar CSV",
            arquivo_csv,
            "auditoria_cns.csv",
            "text/csv",
            key="exportar_auditoria_cns_csv",
        )


def _tela_notificacoes(usuario: dict[str, Any]) -> None:
    st.subheader("Central de notificações")
    chave_paginacao = "pagina_notificacoes_cn"
    filtro_colunas = st.columns([1, 2])
    filtro_leitura = filtro_colunas[0].selectbox(
        "Situação",
        ["Ativas", "Não lidas", "Lidas", "Resolvidas", "Todas"],
        key="filtro_leitura_notificacoes_cn",
        help="Ativas: alertas ainda válidos. Um alerta é resolvido sozinho "
        "quando a etapa é concluída, o prazo muda ou a CN é confirmada.",
    )
    busca = filtro_colunas[1].text_input(
        "Buscar",
        placeholder="Tipo, número da CN ou texto da notificação",
        key="busca_notificacoes_cn",
    ).strip()
    lida, ativas = {
        "Ativas": (None, True),
        "Não lidas": (False, None),
        "Lidas": (True, None),
        "Resolvidas": (None, False),
        "Todas": (None, None),
    }[filtro_leitura]
    estado_filtros = (lida, ativas, busca)
    chave_filtros = f"{chave_paginacao}_filtros_aplicados"
    if st.session_state.get(chave_filtros) != estado_filtros:
        st.session_state[chave_paginacao] = 1
        st.session_state[chave_filtros] = estado_filtros
    limite, deslocamento = parametros_paginacao(chave_paginacao)
    try:
        notificacoes = carregar_notificacoes(
            usuario["email"],
            limite=limite,
            deslocamento=deslocamento,
            usuario=usuario["email"],
            lida=lida,
            busca=busca,
            ativas=ativas,
        )
    except (SQLAlchemyError, PermissionError) as erro:
        exibir_erro_operacao(
            logger,
            "Falha ao carregar notificações das CNs.",
            "Não foi possível carregar as notificações",
            erro,
        )
        return
    notificacoes, tem_proxima = separar_pagina(notificacoes)
    if notificacoes.empty:
        st.info("Não há notificações que correspondam aos filtros selecionados.")
        exibir_controles_paginacao(chave_paginacao, False)
        return
    nao_lidas = notificacoes[notificacoes["Lida"] == 0]
    metricas = st.columns(3)
    metricas[0].metric("Notificações nesta página", len(notificacoes))
    metricas[1].metric("Não lidas nesta página", len(nao_lidas))
    metricas[2].metric("Lidas nesta página", len(notificacoes) - len(nao_lidas))
    for linha in notificacoes.to_dict("records"):
        with st.container(border=True):
            estado, conteudo, horario, acao = st.columns([1.2, 4, 1.6, 1.2])
            estado.markdown(
                "**:blue[:material/mark_email_unread:] Não lida**" if not linha["Lida"]
                else "**:gray[:material/drafts:] Lida**"
            )
            icone = _ICONES_SEVERIDADE.get(linha.get("Severidade") or "", _ICONES_SEVERIDADE["INFO"])
            conteudo.markdown(f"**{icone} {linha['Tipo']} · CN {linha['CN']}**")
            conteudo.write(linha["Notificação"])
            horario.caption(_formatar_data_hora_local(linha["Data/Hora"]))
            if not pd.isna(linha.get("Resolvida em")):
                horario.caption(
                    ":material/check: Resolvida em "
                    + _formatar_data_hora_local(linha["Resolvida em"])
                )
            if not linha["Lida"] and acao.button(
                "Marcar lida",
                key=f"marcar_notificacao_cn_{linha['id']}",
                width="stretch",
            ):
                try:
                    marcar_notificacao_lida(
                        int(linha["id"]),
                        usuario["email"],
                    )
                except (SQLAlchemyError, PermissionError) as erro:
                    exibir_erro_operacao(
                        logger,
                        "Falha ao marcar notificação como lida.",
                        "Não foi possível atualizar a notificação",
                        erro,
                    )
                else:
                    recarregar()
    exibir_controles_paginacao(chave_paginacao, tem_proxima)


def _tela_responsaveis_administracao(usuario: dict[str, Any]) -> None:
    st.subheader("Gestão de responsáveis")
    try:
        responsaveis = listar_responsaveis_administracao(usuario["email"])
        usuarios = listar_usuarios(usuario["email"], "ATIVO")
    except (SQLAlchemyError, PermissionError) as erro:
        exibir_erro_operacao(
            logger,
            "Falha ao carregar administração de responsáveis CN.",
            "Não foi possível carregar os responsáveis",
            erro,
        )
        return

    opcoes = {"Novo responsável": None}
    for linha in responsaveis.itertuples(index=False):
        estado = "Ativo" if linha.ativo else "Inativo"
        opcoes[f"{linha.usuario} · {linha.email} · {estado}"] = int(linha.id)
    escolha = st.selectbox(
        "Responsável",
        list(opcoes),
        key="admin_selecao_responsavel_cn",
    )
    responsavel_id = opcoes[escolha]
    atual = (
        responsaveis[responsaveis["id"] == responsavel_id].iloc[0]
        if responsavel_id is not None
        else None
    )

    if usuarios.empty and atual is None:
        st.info("Cadastre um usuário ativo antes de adicioná-lo como responsável.")
        return

    with st.form(f"form_admin_responsavel_cn_{responsavel_id or 'novo'}"):
        nome = st.text_input(
            "Usuário",
            value=str(atual["usuario"]) if atual is not None else "",
        )
        email = st.text_input(
            "E-mail",
            value=str(atual["email"]) if atual is not None else "",
        )
        setor = st.text_input(
            "Setor",
            value=str(atual["setor"]) if atual is not None else "",
        )
        ativo = st.checkbox(
            "Responsável ativo",
            value=bool(atual["ativo"]) if atual is not None else True,
        )
        motivo_responsavel = st.text_input(
            "Motivo (obrigatório)",
            key=f"motivo_responsavel_cn_{responsavel_id or 'novo'}",
        )
        salvar = st.form_submit_button("Salvar responsável", type="primary")
    if salvar:
        try:
            administrar_responsavel(
                responsavel_id,
                nome,
                email,
                setor,
                ativo,
                usuario["email"],
                motivo=motivo_responsavel,
            )
        except (ValueError, PermissionError, SQLAlchemyError) as erro:
            exibir_erro_operacao(
                logger,
                "Falha ao salvar responsável pela Administração CN's.",
                "Não foi possível salvar o responsável",
                erro,
            )
        else:
            st.success("Responsável atualizado.")
            recarregar()

    st.dataframe(
        responsaveis.rename(
            columns={
                "usuario": "Usuário",
                "email": "E-mail",
                "setor": "Setor",
                "ativo": "Ativo",
            }
        ),
        hide_index=True,
        width="stretch",
    )


def _tela_cadastros_mestres(usuario: dict[str, Any]) -> None:
    st.subheader("Famílias, descrições e código da linha")
    try:
        referencias = carregar_referencias_cns()
    except SQLAlchemyError as erro:
        exibir_erro_operacao(
            logger,
            "Falha ao carregar os cadastros mestres de CN.",
            "Não foi possível carregar os cadastros mestres",
            erro,
        )
        return

    if usuario["perfil"] in PAPEIS_AUDITORIA:
        st.caption(
            "Os cadastros são compartilhados pelo banco de dados. Edite a tabela "
            "ou adicione linhas e salve; a planilha serve para importação inicial "
            "e atualização em massa."
        )
        tabela = pd.DataFrame(
            referencias["linhas"],
            columns=["familia", "descricao", "codigo_linha"],
        )
        chave_tabela = hash(
            tuple(
                (linha["familia"], linha["descricao"], linha["codigo_linha"])
                for linha in referencias["linhas"]
            )
        )
        with st.form("form_cadastros_mestres_cns"):
            editada = st.data_editor(
                tabela,
                num_rows="dynamic",
                hide_index=True,
                width="stretch",
                column_config={
                    "familia": st.column_config.TextColumn("Família"),
                    "descricao": st.column_config.TextColumn("Descrição"),
                    "codigo_linha": st.column_config.TextColumn("Código da Linha"),
                },
                key=f"tabela_cadastros_mestres_cns_{chave_tabela}",
            )
            motivo_cadastros = st.text_input(
                "Motivo da alteração (obrigatório)",
                key="motivo_cadastros_mestres_cns",
            )
            salvar = st.form_submit_button(
                "Salvar cadastros mestres",
                type="primary",
            )
        if salvar:
            try:
                salvar_referencias_cns(
                    {"linhas": editada.to_dict("records")},
                    usuario["email"],
                    motivo=motivo_cadastros,
                )
            except (PermissionError, SQLAlchemyError, ValueError) as erro:
                exibir_erro_operacao(
                    logger,
                    "Falha ao salvar os cadastros mestres de CN.",
                    "Não foi possível salvar os cadastros mestres",
                    erro,
                )
            else:
                st.success("Cadastros mestres salvos no banco de dados.")
                recarregar()
    else:
        st.info("Seu perfil tem acesso de consulta aos cadastros mestres.")
        if referencias["linhas"]:
            st.dataframe(
                pd.DataFrame(referencias["linhas"]).rename(
                    columns={
                        "familia": "Família",
                        "descricao": "Descrição",
                        "codigo_linha": "Código da Linha",
                    }
                ),
                hide_index=True,
                width="stretch",
            )
        else:
            st.info("Ainda não há famílias, descrições ou códigos de linha cadastrados.")


def render_administracao_cadastros_mestres(usuario: dict[str, Any]) -> None:
    # O usuário já foi autenticado e revalidado pelo portão de login do app.
    if usuario["perfil"] != "ADMIN":
        st.error("Somente o perfil ADMIN pode acessar os cadastros mestres.")
        return

    if usuario["perfil"] == "ADMIN":
        mestres, responsaveis = st.tabs(
            ["Famílias, descrições e código da linha", "Responsáveis"]
        )
        with mestres:
            st.info(
                "Esta lista agora é gravada nos Cadastros Mestres (Programas, "
                "Produtos de linha e Linhas), com auditoria. Itens retirados "
                "daqui são desativados, não apagados. Também é possível "
                "mantê-los pelo card Cadastros Mestres."
            )
            _tela_cadastros_mestres(usuario)
        with responsaveis:
            _tela_responsaveis_administracao(usuario)
    else:
        _tela_cadastros_mestres(usuario)
        st.subheader("Responsáveis ativos")
        try:
            responsaveis = carregar_responsaveis()
        except SQLAlchemyError as erro:
            exibir_erro_operacao(
                logger,
                "Falha ao consultar os responsáveis cadastrados.",
                "Não foi possível carregar os responsáveis",
                erro,
            )
        else:
            st.dataframe(
                responsaveis.rename(
                    columns={
                        "usuario": "Usuário",
                        "email": "E-mail",
                        "setor": "Setor",
                    }
                ),
                hide_index=True,
                width="stretch",
            )


def _tela_notificacoes_administracao(usuario: dict[str, Any]) -> None:
    st.subheader("Central de notificações CN")
    chave_paginacao = "pagina_notificacoes_cn_administracao"
    limite, deslocamento = parametros_paginacao(chave_paginacao)
    try:
        notificacoes = carregar_todas_notificacoes_administracao(
            usuario["email"],
            limite=limite,
            deslocamento=deslocamento,
        )
    except (PermissionError, SQLAlchemyError) as erro:
        exibir_erro_operacao(
            logger,
            "Falha ao carregar notificações na Administração CN's.",
            "Não foi possível carregar as notificações",
            erro,
        )
        return
    notificacoes, tem_proxima = separar_pagina(notificacoes)
    if notificacoes.empty:
        st.info("Não há notificações registradas.")
        exibir_controles_paginacao(chave_paginacao, False)
        return
    notificacoes["Data/Hora"] = notificacoes["Data/Hora"].map(
        _formatar_data_hora_local
    )
    st.dataframe(notificacoes, hide_index=True, width="stretch")
    exibir_controles_paginacao(chave_paginacao, tem_proxima)


def _tela_arquivar_importacoes(
    usuario: dict[str, Any],
    dataframe: pd.DataFrame,
) -> None:
    st.subheader("Arquivar CNs importadas")
    st.warning(
        "Arquiva apenas as CNs cuja entrada mais recente veio da importação da "
        "planilha. Nada é apagado: etapas, confirmações, notificações e "
        "auditoria são preservadas e a CN pode ser restaurada."
    )
    try:
        numeros_importados = set(
            listar_numeros_cns_importadas(usuario["email"])
        )
    except (PermissionError, SQLAlchemyError) as erro:
        exibir_erro_operacao(
            logger,
            "Falha ao identificar CNs importadas para arquivamento.",
            "Não foi possível identificar as CNs importadas",
            erro,
        )
        return

    registros_importados = dataframe[
        dataframe["numero_cn"].astype(str).isin(numeros_importados)
    ]
    st.metric("CNs importadas que serão arquivadas", len(registros_importados))
    if registros_importados.empty:
        st.info("Não há CNs importadas ativas para arquivar.")
        return

    st.dataframe(
        _dataframe_exibicao(registros_importados),
        hide_index=True,
        width="stretch",
    )
    motivo = _campo_motivo("motivo_arquivar_importacoes_cns")
    st.caption("Para habilitar, digite exatamente: ARQUIVAR IMPORTAÇÕES")
    confirmacao = st.text_input(
        "Confirmação",
        key="confirmacao_arquivar_importacoes_cns",
    )
    if st.button(
        "Arquivar CNs importadas",
        type="secondary",
        disabled=confirmacao != "ARQUIVAR IMPORTAÇÕES" or not _motivo_valido(motivo),
        key="arquivar_importacoes_cns",
    ):
        try:
            quantidade = arquivar_cns_importadas(usuario["email"], motivo)
        except (PermissionError, SQLAlchemyError, ValueError) as erro:
            exibir_erro_operacao(
                logger,
                "Falha ao arquivar CNs importadas.",
                "Não foi possível arquivar as CNs importadas",
                erro,
            )
        else:
            st.session_state["_resultado_limpeza_importacoes_cns"] = (
                f"{quantidade} CN(s) importada(s) arquivada(s). "
                "Podem ser restauradas em \"CNs arquivadas\"."
            )
            recarregar()


def _tela_cns_arquivadas(usuario: dict[str, Any]) -> None:
    st.subheader("CNs arquivadas")
    try:
        arquivadas = listar_cns_arquivadas(usuario["email"])
    except (PermissionError, SQLAlchemyError) as erro:
        exibir_erro_operacao(
            logger,
            "Falha ao listar CNs arquivadas.",
            "Não foi possível listar as CNs arquivadas",
            erro,
        )
        return
    if arquivadas.empty:
        st.info("Não há CNs arquivadas.")
        return
    arquivadas["Arquivada em"] = arquivadas["Arquivada em"].map(
        _formatar_data_hora_local
    )
    st.dataframe(
        arquivadas.drop(columns=["id"]),
        hide_index=True,
        width="stretch",
    )
    opcoes = {
        f"{linha.CN} — {linha.Descrição}": int(linha.id)
        for linha in arquivadas.itertuples(index=False)
    }
    escolha = st.selectbox(
        "CN a restaurar",
        list(opcoes),
        key="cn_arquivada_restaurar",
    )
    motivo = _campo_motivo("motivo_restaurar_cn")
    if st.button(
        "Restaurar CN",
        type="primary",
        disabled=not _motivo_valido(motivo),
        key="restaurar_cn_arquivada",
    ):
        try:
            restaurar_cn(opcoes[escolha], usuario["email"], motivo)
        except (ValueError, PermissionError, SQLAlchemyError) as erro:
            exibir_erro_operacao(
                logger,
                "Falha ao restaurar CN arquivada.",
                "Não foi possível restaurar a CN",
                erro,
            )
        else:
            st.success("CN restaurada; a restauração foi registrada na auditoria.")
            recarregar()


def _tela_registros_administracao(
    usuario: dict[str, Any],
    responsaveis: pd.DataFrame,
    dataframe: pd.DataFrame,
) -> None:
    st.subheader("Gerenciar CNs existentes")
    if dataframe.empty:
        st.info("Não há CNs cadastradas.")
        return

    selecionado_id = st.session_state.get("_cn_admin_detalhe_id")
    selecionado = dataframe[dataframe["id"] == selecionado_id]
    if selecionado.empty:
        st.session_state.pop("_cn_admin_detalhe_id", None)
        filtrado = _filtrar_cns(dataframe)
        if filtrado.empty:
            st.info("Nenhuma CN encontrada com os filtros informados.")
            return
        st.caption(f"{len(filtrado)} CN(s). Selecione uma linha para abrir os detalhes.")
        nonce = int(st.session_state.get("_tabela_admin_cns_nonce", 0))
        selecao = st.dataframe(
            _dataframe_exibicao(filtrado).reset_index(drop=True),
            hide_index=True,
            width="stretch",
            height=min(520, 42 + 38 * min(len(filtrado), 12)),
            on_select="rerun",
            selection_mode="single-row",
            key=f"tabela_admin_cns_{nonce}",
            column_config={
                "Número CN": st.column_config.TextColumn("CN", width="small"),
                "Descrição": st.column_config.TextColumn("Descrição", width="large"),
                "Família": st.column_config.TextColumn("Família", width="medium"),
                "Status": st.column_config.TextColumn("Status", width="small"),
                "Responsável": st.column_config.TextColumn(
                    "Responsável", width="medium"
                ),
                "Criticidade": st.column_config.TextColumn(
                    "Criticidade", width="small"
                ),
            },
        )
        linhas_selecionadas = selecao.selection.rows
        if linhas_selecionadas:
            registro = filtrado.iloc[int(linhas_selecionadas[0])]
            st.session_state["_cn_admin_detalhe_id"] = int(registro["id"])
            recarregar()
        return

    registro = selecionado.iloc[0]
    st.divider()
    with st.expander("Arquivar esta CN"):
        st.caption(
            "A CN sai das telas operacionais; nada é apagado e ela pode ser "
            "restaurada em \"CNs arquivadas\"."
        )
        motivo = _campo_motivo(f"motivo_arquivar_cn_{registro['id']}")
        confirmar = st.checkbox(
            f"Confirmo o arquivamento de {_formatar_identificador_cn(registro['numero_cn'])}",
            key=f"confirmar_arquivar_cn_{registro['id']}",
        )
        if st.button(
            "Arquivar CN",
            type="secondary",
            disabled=not (confirmar and _motivo_valido(motivo)),
            key=f"arquivar_cn_admin_{registro['id']}",
        ):
            try:
                arquivar_cn(int(registro["id"]), usuario["email"], motivo)
            except (ValueError, PermissionError, SQLAlchemyError) as erro:
                exibir_erro_operacao(
                    logger,
                    "Falha ao arquivar CN pela administração.",
                    "Não foi possível arquivar a CN",
                    erro,
                )
            else:
                st.session_state.pop("_cn_admin_detalhe_id", None)
                st.success("CN arquivada; o evento foi registrado na auditoria.")
                recarregar()
    _render_detalhe_cn(usuario, responsaveis, registro)


def _tela_saneamento_cadastros(usuario: dict[str, Any]) -> None:
    st.subheader(":material/cleaning_services: Saneamento de cadastros")
    st.caption(
        "CNs ativas cuja família (programa) ou descrição (produto) não existe "
        "nos Cadastros Mestres. Para corrigir: cadastre o produto em Cadastros "
        "Mestres › Produtos de linha, ou edite os dados gerais da CN em "
        "Gerenciar CNs escolhendo um produto da lista. O vínculo é refeito "
        "automaticamente a cada gravação."
    )
    try:
        pendentes = listar_cns_sem_cadastro(usuario["email"])
    except (SQLAlchemyError, PermissionError) as erro:
        exibir_erro_operacao(
            logger, "Falha ao listar CNs sem cadastro.",
            "Não foi possível carregar o saneamento", erro,
        )
        return
    if pendentes.empty:
        st.success("Todas as CNs ativas estão ligadas aos Cadastros Mestres.",
               icon=":material/check_circle:")
        return
    st.warning(f"{len(pendentes)} CN(s) sem vínculo completo com os cadastros.")
    st.dataframe(pendentes, hide_index=True, width="stretch")


def _tela_administracao_cns(usuario: dict[str, Any]) -> None:
    if usuario["perfil"] != "ADMIN":
        st.error("Somente o perfil ADMIN pode acessar a Administração CN's.")
        return

    menu = barra_abas(
        [
            "Gerenciar CNs",
            "Arquivar importações",
            "🗄 CNs arquivadas",
            "📦 Backup CN",
            "🔄 Reimportar Base",
            "🗄 Arquivar todas",
            "Notificações CN",
            "Auditoria CN",
            "🧹 Saneamento de cadastros",
        ],
        "cns_admin",
    )
    precisa_dataframe = menu in {"Gerenciar CNs", "Arquivar importações"}
    precisa_responsaveis = menu in {"Gerenciar CNs", "🔄 Reimportar Base"}
    try:
        dataframe = _carregar_cns_tela() if precisa_dataframe else pd.DataFrame()
        responsaveis = (
            _garantir_responsavel_usuario(usuario)
            if precisa_responsaveis
            else pd.DataFrame()
        )
    except SQLAlchemyError as erro:
        exibir_erro_operacao(
            logger,
            "Falha ao carregar dados da Administração CN's.",
            "Não foi possível carregar os dados necessários",
            erro,
        )
        return

    telas = {
        "Gerenciar CNs": lambda: _tela_registros_administracao(usuario, responsaveis, dataframe),
        "Arquivar importações": lambda: _tela_arquivar_importacoes(usuario, dataframe),
        "🗄 CNs arquivadas": lambda: _tela_cns_arquivadas(usuario),
        "📦 Backup CN": lambda: _tela_backup_cns(usuario),
        "🔄 Reimportar Base": lambda: _tela_reimportar_base_cns(usuario, responsaveis),
        "🗄 Arquivar todas": lambda: _tela_arquivar_todas_cns(usuario),
        "Notificações CN": lambda: _tela_notificacoes_administracao(usuario),
        "🧹 Saneamento de cadastros": lambda: _tela_saneamento_cadastros(usuario),
        "Auditoria CN": lambda: _tela_auditoria(usuario, somente_administrador=True),
    }
    with area_secao("cns_admin", menu):
        telas[menu]()


@st.fragment(run_every="60s")
def _processar_escalonamentos_periodicamente() -> None:
    agora = monotonic()
    ultima_execucao = st.session_state.get("_ultima_execucao_escalonamento_cns")
    if ultima_execucao is None:
        st.session_state["_ultima_execucao_escalonamento_cns"] = agora
        return
    if agora - ultima_execucao < 60:
        return
    st.session_state["_ultima_execucao_escalonamento_cns"] = agora
    try:
        notificacoes_criadas = processar_notificacoes_cns()
    except SQLAlchemyError as erro:
        exibir_erro_operacao(
            logger,
            "Falha ao processar escalonamentos de CN.",
            "Não foi possível processar os lembretes das CNs",
            erro,
        )
    else:
        if notificacoes_criadas:
            st.toast(
                f"{notificacoes_criadas} nova(s) notificação(ões) de CN disponível(is)."
            )


def _garantir_responsavel_usuario(
    usuario: dict[str, Any],
    database_url: str | None = None,
) -> pd.DataFrame:
    responsaveis = carregar_responsaveis(database_url)
    if usuario["perfil"] not in PAPEIS_AUDITORIA:
        return responsaveis

    emails_existentes = {
        str(email).strip().casefold() for email in responsaveis["email"]
    }
    usuarios_ativos = listar_usuarios_para_responsaveis(usuario["email"])
    novos_responsaveis = usuarios_ativos[
        usuarios_ativos["perfil"].isin(PAPEIS_AUDITORIA)
        & ~usuarios_ativos["email"].str.casefold().isin(emails_existentes)
    ]
    for candidato in novos_responsaveis.itertuples(index=False):
        salvar_responsavel(
            str(candidato.nome),
            str(candidato.email),
            "Não informado",
            usuario["email"],
            database_url,
        )
    if not novos_responsaveis.empty:
        responsaveis = carregar_responsaveis(database_url)
    return responsaveis


_ORDEM_SITUACAO = {
    SITUACAO_CRITICA: 0,
    SITUACAO_VENCIDA: 1,
    SITUACAO_A_VENCER: 2,
    SITUACAO_SEM_PRAZO: 3,
    SITUACAO_NO_PRAZO: 4,
}
_ICONES_SITUACAO = {
    SITUACAO_CRITICA: "Crítica",
    SITUACAO_VENCIDA: "Vencida",
    SITUACAO_A_VENCER: "A vencer",
    SITUACAO_SEM_PRAZO: "Sem prazo",
    SITUACAO_NO_PRAZO: "No prazo",
}
_ICONES_SEVERIDADE = {"CRÍTICO": ":red[:material/error:]", "ALERTA": ":orange[:material/warning:]",
                      "AVISO": ":orange[:material/schedule:]", "INFO": ":blue[:material/info:]"}


def _pendencias_cns(dataframe: pd.DataFrame, hoje: date) -> pd.DataFrame:
    """Etapas não concluídas de CNs ativas, da mais urgente à menos urgente."""
    colunas = [
        "Situação", "CN", "Etapa", "Responsável da etapa", "Responsável da CN",
        "Prazo", "Dias", "Criticidade", "_ordem",
    ]
    linhas = []
    for registro in dataframe.to_dict("records") if not dataframe.empty else []:
        for etapa in registro.get("etapas") or []:
            situacao, dias = situacao_prazo_etapa(
                etapa.get("data_planejada"), etapa.get("data_conclusao"),
                etapa.get("data_recebimento"), registro.get("criticidade"), hoje,
            )
            if situacao == SITUACAO_CONCLUIDA:
                continue
            linhas.append({
                "Situação": situacao,
                "CN": _formatar_identificador_cn(registro["numero_cn"]),
                "Etapa": etapa["etapa"],
                "Responsável da etapa": str(etapa.get("responsavel_email") or "").casefold(),
                "Responsável da CN": str(registro.get("responsavel_email") or "").casefold(),
                "Prazo": _formatar_data(etapa.get("data_planejada")),
                "Dias": dias,
                "Criticidade": registro.get("criticidade") or "Média",
                "_ordem": _ORDEM_SITUACAO[situacao],
            })
    tabela = pd.DataFrame(linhas, columns=colunas)
    if tabela.empty:
        return tabela
    return tabela.sort_values(
        ["_ordem", "Dias", "CN"], na_position="last", kind="stable", ignore_index=True
    )


def _tela_minhas_pendencias(usuario: dict[str, Any], dataframe: pd.DataFrame) -> None:
    hoje = date.today()
    todas = _pendencias_cns(dataframe, hoje)
    gestor = usuario["perfil"] in PAPEIS_AUDITORIA
    visao = "Minhas"
    if gestor:
        visao = barra_abas(["Minhas", "Toda a equipe"], "pendencias_cns_visao")
    email = usuario["email"].casefold()
    if visao == "Minhas":
        pendencias = todas[
            (todas["Responsável da etapa"] == email) | (todas["Responsável da CN"] == email)
        ]
    else:
        pendencias = todas
    contagem = pendencias["Situação"].value_counts()
    criticas, vencidas, a_vencer, sem_prazo = (
        int(contagem.get(s, 0))
        for s in (SITUACAO_CRITICA, SITUACAO_VENCIDA, SITUACAO_A_VENCER, SITUACAO_SEM_PRAZO)
    )
    kpis([
        {"icone": "🔴", "rotulo": "Críticas", "valor": criticas,
         "contexto": "atraso grave — escalonadas", "tom": "alerta" if criticas else "bom"},
        {"icone": "🟠", "rotulo": "Vencidas", "valor": vencidas,
         "contexto": "prazo passou", "tom": "alerta" if vencidas else "bom"},
        {"icone": "🟡", "rotulo": "A vencer", "valor": a_vencer,
         "contexto": f"nos próximos {DIAS_AVISO_PRAZO} dias",
         "tom": "atencao" if a_vencer else None},
        {"icone": "⚪", "rotulo": "Sem prazo", "valor": sem_prazo,
         "contexto": "etapas sem data planejada"},
    ])
    st.caption(
        f"Crítica: {DIAS_ATRASO_CRITICO} dias ou mais de atraso "
        f"({DIAS_ATRASO_CRITICO_ALTA} se a criticidade da CN for Alta). "
        "Os alertas são enviados ao responsável da etapa; os críticos também ao "
        "responsável da CN e à Qualidade."
    )
    urgentes = pendencias[pendencias["Situação"] != SITUACAO_NO_PRAZO]
    if urgentes.empty:
        st.success("Nenhuma pendência vencida, a vencer ou sem prazo.",
                   icon=":material/thumb_up:")
    else:
        exibicao = urgentes.drop(columns="_ordem").copy()
        exibicao["Situação"] = exibicao["Situação"].map(_ICONES_SITUACAO)
        exibicao["Dias"] = exibicao["Dias"].map(
            lambda d: "" if pd.isna(d) else (f"{-int(d)} de atraso" if d < 0 else
                                             "vence hoje" if d == 0 else f"faltam {int(d)}")
        )
        st.dataframe(colorir(exibicao, {"Situação": COR_SITUACAO}), hide_index=True,
                     width="stretch")
    if visao == "Toda a equipe" and not pendencias.empty:
        st.markdown("**Por responsável da etapa**")
        resumo = pd.crosstab(
            pendencias["Responsável da etapa"],
            pendencias["Situação"].map(_ICONES_SITUACAO),
        )
        ordem = [r for r in (_ICONES_SITUACAO[s] for s in _ORDEM_SITUACAO) if r in resumo.columns]
        st.dataframe(resumo[ordem], width="stretch")


def render_gestao_cns(usuario: dict[str, Any]) -> None:
    # Lembretes a cada 60 s: fragmento próprio, fora do conteúdo.
    _processar_escalonamentos_periodicamente()
    _conteudo_cns(usuario)


SECAO_ORGANOGRAMA = "Organograma semanal"
_SECOES_GESTAO_CNS = ("Nova CN", "Importar planilha", "📜 Auditoria CN", "⚙ Administração CN's")


def secoes_cns(usuario: dict[str, Any]) -> list[str]:
    opcoes = ["Dashboard", "Minhas pendências", "Acompanhamento", "Gantt anual"]
    if tem_permissao(usuario, "organograma.ver"):
        opcoes.append(SECAO_ORGANOGRAMA)
    opcoes.append("Notificações")
    if usuario["perfil"] in PAPEIS_AUDITORIA:
        opcoes.extend(["Nova CN", "Importar planilha", "📜 Auditoria CN"])
    if usuario["perfil"] == "ADMIN":
        opcoes.append("⚙ Administração CN's")
    return opcoes


@st.fragment
def _conteudo_cns(usuario: dict[str, Any]) -> None:
    """Só a Gestão de CNs roda de novo ao trocar de aba (não o app inteiro)."""
    resultado_limpeza = st.session_state.pop(
        "_resultado_limpeza_importacoes_cns",
        None,
    )
    if resultado_limpeza:
        st.success(resultado_limpeza)
    menu = barra_abas(secoes_cns(usuario), "cns", gestao=_SECOES_GESTAO_CNS)
    with area_secao("cns", menu):
        _secao_cns(usuario, menu)


def _secao_cns(usuario: dict[str, Any], menu: str) -> None:
    if menu == SECAO_ORGANOGRAMA:
        render_organograma_semanal(usuario)
        return
    precisa_dataframe = menu in {
        "Dashboard",
        "Minhas pendências",
        "Acompanhamento",
        "Gantt anual",
    }
    precisa_responsaveis = menu in {
        "Acompanhamento",
        "Nova CN",
        "Importar planilha",
    }
    try:
        dataframe = _carregar_cns_tela() if precisa_dataframe else pd.DataFrame()
        responsaveis = (
            _garantir_responsavel_usuario(usuario)
            if precisa_responsaveis
            else pd.DataFrame()
        )
        referencias = (
            carregar_referencias_cns()
            if menu == "Nova CN"
            else {"linhas": []}
        )
    except SQLAlchemyError as erro:
        exibir_erro_operacao(
            logger,
            "Falha ao carregar os dados da Gestão de CN's.",
            "Não foi possível carregar os dados necessários",
            erro,
        )
        return

    if precisa_responsaveis:
        st.session_state["_responsaveis_cns_nomes"] = {
            str(linha.email): str(linha.usuario)
            for linha in responsaveis.itertuples(index=False)
        }
    if (precisa_dataframe or menu == "⚙ Administração CN's") and (
        _engine().dialect.name == "sqlite"
    ):
        st.warning(
            "O banco configurado é SQLite local. No Streamlit Cloud, os dados "
            "podem desaparecer após reinicializações ou novos deploys. Configure "
            "um banco PostgreSQL persistente em Manage app → Settings → Secrets, "
            "usando a chave QMAX_CALIBRACAO_DATABASE_URL."
        )

    if menu == "Dashboard":
        _gerar_dashboard(dataframe)
    elif menu == "Minhas pendências":
        _tela_minhas_pendencias(usuario, dataframe)
    elif menu == "Acompanhamento":
        _tela_acompanhamento(usuario, responsaveis, dataframe)
    elif menu == "Gantt anual":
        _render_gantt_anual(dataframe)
    elif menu == "Nova CN":
        _tela_cadastro(usuario, responsaveis, referencias)
    elif menu == "Importar planilha":
        _tela_importacao(usuario, responsaveis)
    elif menu == "Notificações":
        _tela_notificacoes(usuario)
    elif menu == "📜 Auditoria CN":
        _tela_auditoria(usuario)
    elif menu == "⚙ Administração CN's":
        _tela_administracao_cns(usuario)


__all__ = [
    "analisar_planilha_cns",
    "render_administracao_cadastros_mestres",
    "render_gestao_cns",
]
