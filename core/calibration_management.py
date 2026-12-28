from __future__ import annotations

from datetime import date, datetime, timedelta
from io import BytesIO
import hashlib
import logging
import re
import unicodedata
import warnings
from typing import Any, Iterable, Mapping

import openpyxl
import pandas as pd
import streamlit as st
from openpyxl.utils.datetime import from_excel
from pypdf import PdfWriter
from pypdf.generic import (
    DecodedStreamObject,
    DictionaryObject,
    NameObject,
)
from sqlalchemy.exc import SQLAlchemyError

from config.settings import MAX_SPREADSHEET_FILE_MB
from core.dashboard_imports import validar_planilha_conteudo
from core.ui_feedback import (
    STATUS_CORES,
    exibir_erro_operacao,
    formatar_status,
)
from core.pagination import (
    exibir_controles_paginacao,
    parametros_paginacao,
    separar_pagina,
)
from core.auth import PAPEIS_AUDITORIA, tem_permissao
from core.calibracao_visual import (
    CATEGORIAS_CERTIFICADO,
    MESES_FUTUROS,
    MESES_PASSADOS,
    figura_certificados_mes,
    figura_contagem,
    figura_vencimentos,
    resumo_certificados,
)
from core.certificate_analysis import render_analisador, render_criterios
from core.msa import tela_msa
from core.text_utils import normalizar_codigo
from core.ui_kit import (
    COR_BOM, COR_CRITICO, COR_NEUTRO, COR_OBSERVAR, CONFIG_PLOTLY, area_secao, barra_abas,
    colorir, colorir_coluna, kpis, material, numero_br, recarregar, rotulo_material, sem_emoji,
)
from database.calibration_store import (
    carregar_analise_certificado,
    carregar_auditoria_alteracoes,
    carregar_auditoria_eventos,
    carregar_equipamentos,
    carregar_historico_equipamento,
    COLUNAS_EQUIPAMENTO,
    PERMISSAO_EDITAR,
    STATUS_EQUIPAMENTO,
    atualizar_equipamento,
    criar_equipamento,
    proxima_calibracao,
    validade_por_tipo,
    exportar_dataframe_csv,
    exportar_dataframe_excel,
    importar_equipamentos,
    listar_analises_certificados,
    versao_dados_calibracao,
)
from database.engine import url_configurada


logger = logging.getLogger(__name__)

COLUNAS_CALIBRACAO = {
    "NUMERO_EQUIPAMENTO": (
        "Nº EQUIPAMENTO",
        "NUMERO EQUIPAMENTO",
        "N EQUIPAMENTO",
        "NO EQUIPAMENTO",
    ),
    "DESCRICAO": ("DESCRIÇÃO", "DESCRICAO", "EQUIPAMENTO"),
    "UNIDADE": ("UNIDADE",),
    "CAPACIDADE": ("CAPACIDADE", "CAPACIDADE INSTRUMENTO"),
    "VALOR_DIVISAO_RESOLUCAO": (
        "VALOR DIVISÃO / RESOLUÇÃO",
        "VALOR DIVISAO RESOLUCAO",
        "VALOR DIVISÃO (RESOLUÇÃO)",
        "VALOR DIVISAO RESOLUCAO",
    ),
    "FAIXA_USO": ("FAIXA DE USO", "FAIXA USO"),
    "LOCAL_USO": ("LOCAL DE USO", "LOCAL USO"),
    "PROXIMA_CALIBRACAO": ("PRÓXIMA CALIBRAÇÃO", "PROXIMA CALIBRACAO"),
    "STATUS_CALIBRACAO": ("STATUS CALIBRAÇÃO", "STATUS CALIBRACAO"),
    "DATA_CALIBRACAO": ("DATA CALIBRAÇÃO", "DATA CALIBRACAO"),
    "SETOR": ("SETOR",),
    "FABRICANTE": ("FABRICANTE",),
    "STATUS_EQUIPAMENTO": ("STATUS EQUIPAMENTO",),
    "FREQUENCIA_CALIBRACAO": (
        "FREQUÊNCIA CALIBRAÇÃO",
        "FREQUENCIA CALIBRACAO",
        "VALIDADE CALIBRAÇÃO",
        "VALIDADE CALIBRACAO",
    ),
}
COLUNAS_OBRIGATORIAS_CAL = (
    "NUMERO_EQUIPAMENTO",
    "DESCRICAO",
    "PROXIMA_CALIBRACAO",
    "STATUS_CALIBRACAO",
)
CAMPOS_RELATORIO_CAL = (
    "Nº Equipamento",
    "Descrição",
    "Unidade",
    "Capacidade",
    "Local de Uso",
    "Próxima Calibração",
    "Status Calibração",
    "Fabricante",
    "Setor",
    "Status Equipamento",
)
ROTULOS_COLUNAS = {
    "NUMERO_EQUIPAMENTO": "Nº Equipamento",
    "DESCRICAO": "Descrição",
    "UNIDADE": "Unidade",
    "CAPACIDADE": "Capacidade",
    "VALOR_DIVISAO_RESOLUCAO": "Valor Divisão / Resolução",
    "FAIXA_USO": "Faixa de Uso",
    "LOCAL_USO": "Local de Uso",
    "PROXIMA_CALIBRACAO": "Próxima Calibração",
    "STATUS_CALIBRACAO": "Status Calibração",
    "DATA_CALIBRACAO": "Data Calibração",
    "SETOR": "Setor",
    "FABRICANTE": "Fabricante",
    "STATUS_EQUIPAMENTO": "Status Equipamento",
    "DIAS_RESTANTES": "Dias Restantes",
}
STATUS_CALIBRACAO = ("VENCIDO", "A VENCER", "NO PRAZO", "SEM PRÓXIMA CALIBRAÇÃO")
STATUS_INATIVOS = {"RETIRADO DE USO", "EXTRAVIADO"}
CORES_STATUS_CALIBRACAO = {
    status: STATUS_CORES[status] for status in STATUS_CALIBRACAO
}
PALETA_GRAFICOS_CALIBRACAO = (
    "#e99a2b",
    "#4da3ff",
    "#2ecc71",
    "#b07ce8",
    "#f06f68",
    "#32c5c0",
    "#f4cf58",
    "#7189ff",
    "#ed7db7",
    "#9abf45",
)


class ErroEstruturaCalibracao(ValueError):
    pass


def _normalizar_cabecalho(valor: Any) -> str:
    if valor is None:
        return ""
    texto = unicodedata.normalize("NFKD", str(valor))
    texto = "".join(caractere for caractere in texto if not unicodedata.combining(caractere))
    texto = texto.replace("º", " ").replace("°", " ")
    return " ".join(re.sub(r"[^A-Z0-9]+", " ", texto.upper()).split())


def _indice_cabecalhos(valores: Iterable[Any]) -> dict[str, int]:
    indices: dict[str, int] = {}
    for indice, valor in enumerate(valores):
        chave = _normalizar_cabecalho(valor)
        if chave:
            indices.setdefault(chave, indice)
    return indices


def _mapear_colunas(valores: Iterable[Any]) -> dict[str, int]:
    indices = _indice_cabecalhos(valores)
    mapeamento: dict[str, int] = {}
    for canonica, aliases in COLUNAS_CALIBRACAO.items():
        for alias in aliases:
            indice = indices.get(_normalizar_cabecalho(alias))
            if indice is not None:
                mapeamento[canonica] = indice
                break
    return mapeamento


def validar_estrutura_cal(colunas: Iterable[Any] | pd.DataFrame) -> bool:
    if isinstance(colunas, pd.DataFrame):
        valores = colunas.columns
    else:
        valores = colunas
    mapeamento = _mapear_colunas(valores)
    ausentes = [
        ROTULOS_COLUNAS[coluna]
        for coluna in COLUNAS_OBRIGATORIAS_CAL
        if coluna not in mapeamento
    ]
    if ausentes:
        logger.error(
            "Estrutura da aba CAL inválida; cabeçalhos obrigatórios ausentes: %s",
            ", ".join(ausentes),
        )
        return False
    return True


def _valor_celula(celula: Any) -> Any:
    valor = celula.value
    if celula.data_type == "f" or (isinstance(valor, str) and valor.startswith("=")):
        return None
    return valor


def _encontrar_linha_cabecalho(worksheet: Any) -> tuple[int, dict[str, int]]:
    for numero_linha, linha in enumerate(worksheet.iter_rows(), start=1):
        mapeamento = _mapear_colunas(_valor_celula(celula) for celula in linha)
        if all(coluna in mapeamento for coluna in COLUNAS_OBRIGATORIAS_CAL):
            return numero_linha, mapeamento
    logger.error("Estrutura da aba CAL inválida; cabeçalhos obrigatórios não encontrados.")
    raise ErroEstruturaCalibracao(
        "A estrutura da aba CAL foi alterada. Os cabeçalhos obrigatórios não foram encontrados."
    )


def _data_calibracao(valor: Any, epoch: datetime) -> date | None:
    if valor is None or valor is pd.NaT:
        return None
    if isinstance(valor, datetime):
        return valor.date()
    if isinstance(valor, date):
        return valor
    if isinstance(valor, (int, float)) and not isinstance(valor, bool):
        try:
            convertido = from_excel(valor, epoch)
        except (TypeError, ValueError, OverflowError):
            return None
        return convertido.date() if isinstance(convertido, datetime) else convertido
    if isinstance(valor, str):
        texto = valor.strip()
        if not texto:
            return None
        formato_iso = re.match(r"^\d{4}-\d{2}-\d{2}(?:$|[T ])", texto)
        convertido = pd.to_datetime(
            texto,
            dayfirst=formato_iso is None,
            errors="coerce",
        )
        if pd.isna(convertido):
            return None
        return convertido.date()
    return None


def _numero_dias(valor: Any) -> int | None:
    if valor is None or isinstance(valor, bool):
        return None
    try:
        numero = float(str(valor).strip().replace(",", "."))
    except (TypeError, ValueError):
        return None
    if not numero.is_integer() or numero <= 0:
        return None
    return int(numero)


def _mapa_periodicidade(workbook: Any) -> dict[str, int]:
    if "DADOS APOIO" not in workbook.sheetnames:
        return {}
    worksheet = workbook["DADOS APOIO"]
    cabecalho_encontrado: tuple[int, dict[str, int]] | None = None
    for numero_linha, linha in enumerate(worksheet.iter_rows(), start=1):
        indices = _indice_cabecalhos(_valor_celula(celula) for celula in linha)
        indice_equipamento = indices.get("EQUIPAMENTO")
        indice_validade = indices.get("VALIDADE CALIBRACAO")
        if indice_equipamento is not None and indice_validade is not None:
            cabecalho_encontrado = (
                numero_linha,
                {"equipamento": indice_equipamento, "validade": indice_validade},
            )
            break
    if cabecalho_encontrado is None:
        return {}

    linha_cabecalho, indices = cabecalho_encontrado
    periodicidades: dict[str, int] = {}
    for linha in worksheet.iter_rows(min_row=linha_cabecalho + 1):
        equipamento = _valor_celula(linha[indices["equipamento"]])
        dias = _numero_dias(_valor_celula(linha[indices["validade"]]))
        chave = normalizar_codigo(equipamento)
        if chave and dias is not None:
            periodicidades[chave] = dias
    return periodicidades


def calcular_dias_restantes(data_calibracao: Any, hoje: date | None = None) -> int | None:
    data_alvo = _data_calibracao(data_calibracao, datetime(1899, 12, 30))
    if data_alvo is None:
        return None
    return (data_alvo - (hoje or date.today())).days


def classificar_vencimento(
    proxima_calibracao: Any,
    hoje: date | None = None,
) -> str:
    dias_restantes = calcular_dias_restantes(proxima_calibracao, hoje)
    if dias_restantes is None:
        return "SEM PRÓXIMA CALIBRAÇÃO"
    if dias_restantes < 0:
        return "VENCIDO"
    if dias_restantes <= 30:
        return "A VENCER"
    return "NO PRAZO"


def _calcular_proxima_data(
    valor_proxima: Any,
    valor_data_calibracao: Any,
    periodicidades: dict[str, int],
    equipamento: Any,
    epoch: datetime,
) -> date | None:
    if valor_proxima is not None:
        return _data_calibracao(valor_proxima, epoch)

    data_base = _data_calibracao(valor_data_calibracao, epoch)
    dias = periodicidades.get(normalizar_codigo(equipamento))
    if data_base is None or dias is None:
        return None
    return data_base + timedelta(days=dias)


def _ler_aba_cal(workbook: Any) -> pd.DataFrame:
    nome_aba = next(
        (nome for nome in workbook.sheetnames if _normalizar_cabecalho(nome) == "CAL"),
        None,
    )
    if nome_aba is None:
        logger.error("Planilha de calibração sem a aba CAL.")
        raise ErroEstruturaCalibracao(
            'A aba "CAL" não foi encontrada no arquivo selecionado.'
        )
    worksheet = workbook[nome_aba]
    try:
        linha_cabecalho, indices = _encontrar_linha_cabecalho(worksheet)
    except ErroEstruturaCalibracao:
        validar_estrutura_cal(
            valor
            for linha in worksheet.iter_rows()
            for valor in (_valor_celula(celula) for celula in linha)
        )
        raise

    periodicidades = _mapa_periodicidade(workbook)
    indices_canonicos = {
        coluna: indices.get(coluna) for coluna in COLUNAS_CALIBRACAO
    }
    linhas: list[dict[str, Any]] = []
    for linha in worksheet.iter_rows(min_row=linha_cabecalho + 1):
        valores = {
            coluna: _valor_celula(linha[indice]) if indice is not None else None
            for coluna, indice in indices_canonicos.items()
        }
        codigo = valores["NUMERO_EQUIPAMENTO"]
        descricao = valores["DESCRICAO"]
        if all(valor is None or str(valor).strip() == "" for valor in (codigo, descricao)):
            continue
        data_prevista = _calcular_proxima_data(
            valores["PROXIMA_CALIBRACAO"],
            valores["DATA_CALIBRACAO"],
            periodicidades,
            descricao,
            workbook.epoch,
        )
        fabricante = valores["FABRICANTE"]
        if fabricante is None or str(fabricante).strip() in {"", "-"}:
            fabricante = "Não Definido"
        valores["FABRICANTE"] = fabricante
        valores["PROXIMA_CALIBRACAO"] = data_prevista
        valores["DIAS_RESTANTES"] = (
            (data_prevista - date.today()).days if data_prevista is not None else None
        )
        valores["STATUS_CALIBRACAO"] = classificar_vencimento(data_prevista)
        linhas.append(valores)

    dataframe = pd.DataFrame(linhas)
    for coluna in COLUNAS_CALIBRACAO:
        if coluna not in dataframe:
            dataframe[coluna] = pd.Series(dtype="object")
    if "DIAS_RESTANTES" not in dataframe:
        dataframe["DIAS_RESTANTES"] = pd.Series(dtype="Int64")

    dataframe = dataframe.rename(columns=ROTULOS_COLUNAS)
    dataframe["Código Normalizado"] = dataframe["Nº Equipamento"].apply(normalizar_codigo)
    dataframe["Próxima Calibração"] = pd.to_datetime(
        dataframe["Próxima Calibração"],
        errors="coerce",
    )
    dataframe["Dias Restantes"] = pd.to_numeric(
        dataframe["Dias Restantes"],
        errors="coerce",
    ).astype("Int64")
    for coluna in dataframe.columns:
        if coluna not in {"Próxima Calibração", "Dias Restantes"}:
            dataframe[coluna] = dataframe[coluna].where(dataframe[coluna].notna(), "")
    return dataframe


@st.cache_data(show_spinner=False)
def _carregar_calibracao_cache(conteudo: bytes) -> pd.DataFrame:
    validar_planilha_conteudo(conteudo, "calibracao.xlsx")
    with warnings.catch_warnings(record=True) as avisos:
        warnings.simplefilter("always", UserWarning)
        workbook = openpyxl.load_workbook(
            BytesIO(conteudo),
            data_only=False,
            read_only=False,
        )
    for aviso in avisos:
        logger.warning("Aviso ao abrir planilha de calibração: %s", aviso.message)
    try:
        return _ler_aba_cal(workbook)
    finally:
        workbook.close()


def carregar_calibracao(arquivo: Any) -> pd.DataFrame:
    try:
        if isinstance(arquivo, (bytes, bytearray)):
            conteudo = bytes(arquivo)
        elif hasattr(arquivo, "getvalue"):
            conteudo = arquivo.getvalue()
        elif hasattr(arquivo, "read"):
            conteudo = arquivo.read()
        else:
            raise TypeError("O arquivo de calibração não é um upload Excel válido.")
        if not conteudo:
            raise ValueError("O arquivo de calibração está vazio.")
        return _carregar_calibracao_cache(conteudo)
    except ErroEstruturaCalibracao:
        raise
    except (OSError, ValueError, TypeError, KeyError, openpyxl.utils.exceptions.InvalidFileException) as erro:
        logger.exception("Falha ao carregar a aba CAL.")
        raise ValueError(
            f"Não foi possível carregar a aba CAL: {erro}"
        ) from erro


def importar_planilha_cal(arquivo: Any, usuario: str) -> dict[str, int]:
    dataframe = carregar_calibracao(arquivo)
    return importar_equipamentos(dataframe, usuario)


def _valor_legivel(valor: Any) -> str:
    if valor is None or (not isinstance(valor, str) and pd.isna(valor)):
        return ""
    if isinstance(valor, (pd.Timestamp, datetime, date)):
        return pd.Timestamp(valor).strftime("%d/%m/%Y")
    return str(valor)


def _equipamentos_ativos(dataframe: pd.DataFrame) -> pd.Series:
    status = dataframe["Status Equipamento"].astype(str).map(_normalizar_cabecalho)
    return ~status.isin(STATUS_INATIVOS)


def _top_contagens(dataframe: pd.DataFrame, coluna: str, top: int = 10) -> pd.DataFrame:
    valores = (
        dataframe[coluna]
        .fillna("")
        .astype(str)
        .str.strip()
        .replace("", "Não Definido")
    )
    contagens = valores.value_counts().head(top).rename_axis(coluna).reset_index(name="Quantidade")
    return contagens.sort_values("Quantidade", ascending=True)


def gerar_dashboard_calibracao(dataframe: pd.DataFrame, hoje: date | None = None) -> None:
    if dataframe.empty:
        st.info("A aba CAL não contém equipamentos para apresentar.")
        return
    hoje = hoje or date.today()

    ativo = _equipamentos_ativos(dataframe)
    total_ativos = int(ativo.sum())
    retirados = int(
        dataframe["Status Equipamento"]
        .astype(str)
        .map(_normalizar_cabecalho)
        .eq("RETIRADO DE USO")
        .sum()
    )
    vencidos = int(dataframe["Status Calibração"].eq("VENCIDO").sum())
    a_vencer = int(dataframe["Status Calibração"].eq("A VENCER").sum())
    no_prazo = dataframe["Status Calibração"].eq("NO PRAZO")
    equipamentos_ok = int((ativo & no_prazo).sum())
    conformidade = equipamentos_ok / total_ativos if total_ativos else 0.0
    fabricantes_indefinidos = int(
        dataframe["Fabricante"].astype(str).eq("Não Definido").sum()
    )
    sem_data = int(dataframe["Próxima Calibração"].isna().sum())
    duplicados_mask = (
        dataframe["Código Normalizado"].ne("")
        & dataframe["Código Normalizado"].duplicated(keep=False)
    )
    duplicados = int(duplicados_mask.sum())

    kpis([
        {"icone": "📏", "rotulo": "Equipamentos", "valor": len(dataframe),
         "contexto": f"{total_ativos} ativos"},
        {"icone": "🟢", "rotulo": "No prazo", "valor": int(no_prazo.sum()),
         "contexto": "calibração em dia", "tom": "bom"},
        {"icone": "🟡", "rotulo": "A vencer (30 dias)", "valor": a_vencer,
         "contexto": "programar calibração", "tom": "atencao" if a_vencer else None},
        {"icone": "🔴", "rotulo": "Vencidos", "valor": vencidos,
         "contexto": "fora da validade", "tom": "alerta" if vencidos else "bom"},
        {"icone": "✅", "rotulo": "Conformidade",
         "valor": f"{numero_br(conformidade * 100)}%",
         "contexto": f"{equipamentos_ok} de {total_ativos} ativos no prazo",
         "progresso": conformidade,
         "tom": "bom" if conformidade >= 0.9 else "atencao" if conformidade >= 0.75 else "alerta",
         "dica": "Equipamentos ativos com calibração no prazo ÷ equipamentos ativos."},
        {"icone": "📦", "rotulo": "Retirados de uso", "valor": retirados,
         "contexto": "fora da conta de conformidade"},
    ])
    if sem_data or duplicados or fabricantes_indefinidos:
        st.markdown("##### :material/cleaning_services: Qualidade do cadastro")
        kpis([
            {"icone": "📅", "rotulo": "Sem próxima calibração", "valor": sem_data,
             "contexto": "sem data de vencimento", "tom": "atencao" if sem_data else None},
            {"icone": "👯", "rotulo": "Equipamentos duplicados", "valor": duplicados,
             "contexto": "mesmo número em mais de uma linha",
             "tom": "atencao" if duplicados else None},
            {"icone": "🏷️", "rotulo": "Fabricante não definido",
             "valor": fabricantes_indefinidos, "contexto": "completar na planilha CAL",
             "tom": "atencao" if fabricantes_indefinidos else None},
        ])

    if dataframe["Próxima Calibração"].notna().any():
        figura, fora = figura_vencimentos(dataframe, hoje)
        st.plotly_chart(figura, width="stretch", config=CONFIG_PLOTLY)
        if fora:
            st.caption(
                f"{fora} equipamento(s) com vencimento fora da janela exibida "
                f"({MESES_PASSADOS} meses atrás a {MESES_FUTUROS} à frente)."
            )
    else:
        st.info("Não há datas de calibração disponíveis para o gráfico mensal.")

    total = len(dataframe)
    setor, fabricante, tipo = st.columns(3)
    setor.plotly_chart(
        figura_contagem(_top_contagens(dataframe, "Setor", 12), "Setor",
                        "Equipamentos por setor", total),
        width="stretch", config=CONFIG_PLOTLY,
    )
    fabricante.plotly_chart(
        figura_contagem(_top_contagens(dataframe, "Fabricante", 12), "Fabricante",
                        "Equipamentos por fabricante", total),
        width="stretch", config=CONFIG_PLOTLY,
    )
    tipo.plotly_chart(
        figura_contagem(_top_contagens(dataframe, "Descrição", 12), "Descrição",
                        "Tipos de equipamento (top 12)", total),
        width="stretch", config=CONFIG_PLOTLY,
    )


def _filtrar_equipamentos(dataframe: pd.DataFrame, prefixo: str) -> pd.DataFrame:
    filtros = st.columns(4)
    filtro_codigo = filtros[0].text_input("Número Equipamento", key=f"{prefixo}_numero")
    filtro_descricao = filtros[1].text_input("Descrição", key=f"{prefixo}_descricao")
    setores = ["Todos", *sorted(dataframe["Setor"].astype(str).replace("", "Não Definido").unique())]
    fabricantes = [
        "Todos",
        *sorted(dataframe["Fabricante"].astype(str).replace("", "Não Definido").unique()),
    ]
    filtro_setor = filtros[2].selectbox("Setor", setores, key=f"{prefixo}_setor")
    filtro_fabricante = filtros[3].selectbox(
        "Fabricante",
        fabricantes,
        key=f"{prefixo}_fabricante",
    )

    segunda_linha = st.columns(3)
    filtro_status_cal = segunda_linha[0].selectbox(
        "Status Calibração",
        ["Todos", *STATUS_CALIBRACAO],
        format_func=lambda status: (
            "Todos" if status == "Todos" else formatar_status(status)
        ),
        key=f"{prefixo}_status_cal",
    )
    status_equipamentos = sorted(
        dataframe["Status Equipamento"].astype(str).replace("", "Não Definido").unique()
    )
    filtro_status_equip = segunda_linha[1].selectbox(
        "Status Equipamento",
        ["Todos", *status_equipamentos],
        key=f"{prefixo}_status_equip",
    )
    locais = sorted(dataframe["Local de Uso"].astype(str).replace("", "Não Definido").unique())
    filtro_local = segunda_linha[2].selectbox(
        "Local de Uso",
        ["Todos", *locais],
        key=f"{prefixo}_local",
    )

    filtrado = dataframe.copy()
    codigo_digitado = normalizar_codigo(filtro_codigo)
    if codigo_digitado:
        filtrado = filtrado[
            filtrado["Código Normalizado"].str.contains(
                re.escape(codigo_digitado),
                na=False,
            )
        ]
    if filtro_descricao.strip():
        filtrado = filtrado[
            filtrado["Descrição"].astype(str).str.contains(
                re.escape(filtro_descricao.strip()),
                case=False,
                na=False,
            )
        ]
    for coluna, filtro in (
        ("Setor", filtro_setor),
        ("Fabricante", filtro_fabricante),
        ("Status Calibração", filtro_status_cal),
        ("Status Equipamento", filtro_status_equip),
        ("Local de Uso", filtro_local),
    ):
        if filtro != "Todos":
            filtrado = filtrado[filtrado[coluna].astype(str).replace("", "Não Definido") == filtro]
    return filtrado


def exportar_excel_calibracao(
    dataframe: pd.DataFrame,
    nome_aba: str = "Calibracao",
    contexto: dict[str, Any] | None = None,
) -> bytes:
    return exportar_dataframe_excel(
        dataframe.drop(columns=["Código Normalizado"], errors="ignore"),
        nome_aba,
        contexto=contexto,
        ajustar_largura=True,
    )


def _exportar_csv_calibracao(
    dataframe: pd.DataFrame,
    contexto: dict[str, Any] | None = None,
) -> bytes:
    return exportar_dataframe_csv(
        dataframe.drop(columns=["Código Normalizado"], errors="ignore"),
        contexto=contexto,
    )


def _texto_pdf(texto: Any) -> str:
    dados = _valor_legivel(texto).encode("cp1252", errors="replace")
    resultado = []
    for byte in dados:
        if byte in (ord("("), ord(")"), ord("\\")):
            resultado.append("\\" + chr(byte))
        elif 32 <= byte <= 126:
            resultado.append(chr(byte))
        else:
            resultado.append(f"\\{byte:03o}")
    return "".join(resultado)


def _pdf_calibracao(dataframe: pd.DataFrame) -> bytes:
    writer = PdfWriter()
    font = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
            NameObject("/Encoding"): NameObject("/WinAnsiEncoding"),
        }
    )
    font_ref = writer._add_object(font)
    largura_pagina, altura_pagina = 842, 595
    colunas = [coluna for coluna in CAMPOS_RELATORIO_CAL if coluna in dataframe.columns]
    linhas: list[list[str]] = [
        [_valor_legivel(valor) for valor in linha]
        for linha in dataframe[colunas].itertuples(index=False, name=None)
    ]
    larguras = [13, 24, 9, 15, 18, 13, 14, 14, 18, 20]
    larguras = larguras[: len(colunas)]
    limite_linhas = 29
    paginas = [
        linhas[inicio : inicio + limite_linhas]
        for inicio in range(0, len(linhas), limite_linhas)
    ] or [[]]

    for numero_pagina, linhas_pagina in enumerate(paginas, start=1):
        comandos = [
            "BT /F1 15 Tf 30 560 Td (Relatorio de Gestao de Calibracao) Tj ET",
            f"BT /F1 8 Tf 30 542 Td (Pagina {numero_pagina} de {len(paginas)} | Registros: {len(linhas)}) Tj ET",
        ]
        y = 520
        comandos.append(f"BT /F1 7 Tf 30 {y} Td ({_texto_pdf(' | '.join(colunas))}) Tj ET")
        y -= 15
        for linha in linhas_pagina:
            celulas = []
            for valor, largura in zip(linha, larguras):
                celulas.append(valor.replace("\r", " ").replace("\n", " ")[:largura])
            texto = " | ".join(celulas)
            comandos.append(f"BT /F1 6 Tf 30 {y} Td ({_texto_pdf(texto)}) Tj ET")
            y -= 15

        pagina = writer.add_blank_page(width=largura_pagina, height=altura_pagina)
        pagina[NameObject("/Resources")] = DictionaryObject(
            {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font_ref})}
        )
        conteudo = DecodedStreamObject()
        conteudo.set_data(("\n".join(comandos)).encode("ascii"))
        pagina[NameObject("/Contents")] = writer._add_object(conteudo)

    buffer = BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


CATEGORIAS_ALERTA = ("Vencidos", "Próximos 30 dias", "Próximos 60 dias")
# Status de calibração colorido nas tabelas (o texto continua o mesmo).
_COR_STATUS_CAL = {"VENCIDO": COR_CRITICO, "A VENCER": COR_OBSERVAR, "NO PRAZO": COR_BOM,
                   "SEM PRÓXIMA CALIBRAÇÃO": COR_NEUTRO}
_COR_CERTIFICADO = {"Aprovado": COR_BOM, "Reprovado": COR_CRITICO, "Revisão": COR_OBSERVAR,
                    "Não analisado": COR_NEUTRO}
COLUNAS_ALERTA = ("Nº Equipamento", "Descrição", "Setor", "Local de Uso", "Fabricante",
                  "Próxima Calibração", "Dias Restantes")


def _mascaras_alerta(dataframe: pd.DataFrame) -> dict[str, pd.Series]:
    dias = dataframe["Dias Restantes"]
    return {
        CATEGORIAS_ALERTA[0]: dias.lt(0).fillna(False),
        CATEGORIAS_ALERTA[1]: dias.between(0, 30, inclusive="both").fillna(False),
        CATEGORIAS_ALERTA[2]: dias.between(31, 60, inclusive="both").fillna(False),
    }


def gerar_alertas_calibracao(dataframe: pd.DataFrame) -> None:
    mascaras = _mascaras_alerta(dataframe)
    contagens = {titulo: int(mascara.sum()) for titulo, mascara in mascaras.items()}
    kpis([
        {"icone": "🔴", "rotulo": "Vencidos", "valor": contagens[CATEGORIAS_ALERTA[0]],
         "contexto": "calibrar com prioridade",
         "tom": "alerta" if contagens[CATEGORIAS_ALERTA[0]] else "bom"},
        {"icone": "🟡", "rotulo": "Próximos 30 dias", "valor": contagens[CATEGORIAS_ALERTA[1]],
         "contexto": "programar agora",
         "tom": "atencao" if contagens[CATEGORIAS_ALERTA[1]] else None},
        {"icone": "🔵", "rotulo": "Próximos 60 dias", "valor": contagens[CATEGORIAS_ALERTA[2]],
         "contexto": "planejar o mês seguinte"},
    ])
    titulo = barra_abas(list(CATEGORIAS_ALERTA), "cal_alertas")
    grupo = dataframe.loc[mascaras[titulo]].sort_values("Próxima Calibração",
                                                        na_position="last")
    with area_secao("cal_alertas", titulo):
        if grupo.empty:
            st.success("Nenhum equipamento nesta categoria.")
            return
        tabela = grupo.reindex(columns=COLUNAS_ALERTA)
        st.dataframe(
            colorir(tabela, {"Status Calibração": _COR_STATUS_CAL}),
            hide_index=True,
            width="stretch",
            column_config={
                "Próxima Calibração": st.column_config.DateColumn(format="DD/MM/YYYY"),
                "Dias Restantes": st.column_config.NumberColumn(
                    "Dias", help="Negativo = dias de atraso.", format="%d dias"
                ),
            },
        )
        st.download_button(
            f"Exportar {titulo}",
            exportar_excel_calibracao(grupo, "Alertas", {"Categoria": titulo}),
            file_name=f"alertas_{titulo.split()[-1].lower()}.xlsx",
            mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            key=f"exportar_alerta_{titulo}",
        )


def gerar_relatorio_calibracao(dataframe: pd.DataFrame) -> None:
    st.subheader("Relatórios de calibração")
    criterio = st.selectbox(
        "Filtro do relatório",
        ["Todos", "Vencidos", "A Vencer", "No Prazo", "Por Setor", "Por Fabricante"],
        key="filtro_relatorio_cal",
    )
    filtrado = dataframe.copy()
    contexto_relatorio: dict[str, Any] = {"Filtro": criterio}
    if criterio in {"Vencidos", "A Vencer", "No Prazo"}:
        filtrado = _filtrar_status_relatorio(filtrado, criterio)
    elif criterio == "Por Setor":
        setor = st.selectbox(
            "Setor",
            sorted(filtrado["Setor"].astype(str).replace("", "Não Definido").unique()),
            key="relatorio_cal_setor",
        )
        filtrado = filtrado[
            filtrado["Setor"].astype(str).replace("", "Não Definido") == setor
        ]
        contexto_relatorio["Setor"] = setor
    elif criterio == "Por Fabricante":
        fabricante = st.selectbox(
            "Fabricante",
            sorted(filtrado["Fabricante"].astype(str).replace("", "Não Definido").unique()),
            key="relatorio_cal_fabricante",
        )
        filtrado = filtrado[
            filtrado["Fabricante"].astype(str).replace("", "Não Definido")
            == fabricante
        ]
        contexto_relatorio["Fabricante"] = fabricante

    relatorio = filtrado.reindex(columns=CAMPOS_RELATORIO_CAL)
    if st.button("GERAR REPORT CAL", type="primary", key="gerar_report_cal"):
        st.session_state["_relatorio_cal_gerado"] = relatorio.copy()
        st.session_state["_relatorio_cal_contexto"] = contexto_relatorio.copy()

    if "_relatorio_cal_gerado" not in st.session_state:
        st.caption("Selecione um filtro e gere o relatório para habilitar as exportações.")
        return

    resultado = st.session_state["_relatorio_cal_gerado"]
    contexto_exportacao = st.session_state.get(
        "_relatorio_cal_contexto",
        contexto_relatorio,
    )
    st.caption(f"Relatório pronto: {len(resultado)} registro(s).")
    st.dataframe(colorir(resultado, {"Status Calibração": _COR_STATUS_CAL}), hide_index=True,
                 width="stretch")
    downloads = st.columns(3)
    downloads[0].download_button(
        "Excel",
        exportar_excel_calibracao(
            resultado,
            "Report CAL",
            contexto_exportacao,
        ),
        "report_cal.xlsx",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        key="download_report_cal_excel",
    )
    downloads[1].download_button(
        "CSV",
        _exportar_csv_calibracao(resultado, contexto_exportacao),
        "report_cal.csv",
        "text/csv",
        key="download_report_cal_csv",
    )
    downloads[2].download_button(
        "PDF",
        _pdf_calibracao(resultado),
        "report_cal.pdf",
        "application/pdf",
        key="download_report_cal_pdf",
    )


def _filtrar_status_relatorio(
    dataframe: pd.DataFrame,
    criterio: str,
) -> pd.DataFrame:
    status = {
        "Vencidos": "VENCIDO",
        "A Vencer": "A VENCER",
        "No Prazo": "NO PRAZO",
    }.get(criterio)
    if status is None:
        raise ValueError(f"Filtro de relatório desconhecido: {criterio}.")
    return dataframe[dataframe["Status Calibração"] == status]


_CAMPOS_FORM = (("unidade", "Unidade"), ("capacidade", "Capacidade"),
                ("valor_divisao_resolucao", "Valor divisão / resolução"),
                ("faixa_uso", "Faixa de uso"))


def _opcoes(dataframe: pd.DataFrame, coluna: str) -> list[str]:
    if dataframe.empty or coluna not in dataframe:
        return []
    valores = dataframe[coluna].astype(str).str.strip()
    return sorted({v for v in valores if v and v not in {"-", "nan"}})


def _campos_equipamento(dataframe: pd.DataFrame, prefixo: str,
                        atual: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Campos comuns ao cadastro e à edição (dentro de um st.form)."""
    atual = atual or {}

    def lista(rotulo, coluna, campo, chave, coluna_tela):
        opcoes = _opcoes(dataframe, coluna)
        valor = str(atual.get(campo) or "").strip()
        if valor and valor not in opcoes:
            opcoes = [valor, *opcoes]
        return coluna_tela.selectbox(
            rotulo, opcoes, index=opcoes.index(valor) if valor else None,
            accept_new_options=True, placeholder="Escolha ou digite",
            key=f"{prefixo}_{chave}")

    c1, c2, c3 = st.columns(3)
    dados: dict[str, Any] = {
        "descricao": lista("Descrição (tipo)", "Descrição", "descricao", "desc", c1),
        "setor": lista("Setor", "Setor", "setor", "setor", c2),
        "local_uso": lista("Local de uso", "Local de Uso", "local_uso", "local", c3),
    }
    c1, c2, c3 = st.columns(3)
    dados["fabricante"] = lista("Fabricante", "Fabricante", "fabricante", "fab", c1)
    status = str(atual.get("status_equipamento") or "ATIVO")
    dados["status_equipamento"] = c2.selectbox(
        "Status do equipamento", STATUS_EQUIPAMENTO,
        index=STATUS_EQUIPAMENTO.index(status) if status in STATUS_EQUIPAMENTO else 0,
        key=f"{prefixo}_status")
    colunas = st.columns(4)
    for coluna_tela, (campo, rotulo) in zip(colunas, _CAMPOS_FORM):
        dados[campo] = coluna_tela.text_input(rotulo, value=str(atual.get(campo) or ""),
                                              key=f"{prefixo}_{campo}")
    c1, c2 = st.columns(2)
    data_atual = pd.to_datetime(atual.get("data_calibracao") or None, errors="coerce")
    dados["data_calibracao"] = c1.date_input(
        "Data da última calibração", value=None if pd.isna(data_atual) else data_atual.date(),
        max_value=date.today(), format="DD/MM/YYYY", key=f"{prefixo}_data",
        help="Vazio = equipamento ainda sem calibração.")
    dias_atual = _numero_dias(atual.get("frequencia_calibracao"))
    dados["frequencia_calibracao"] = c2.number_input(
        "Validade da calibração (dias)", min_value=1, max_value=3650, step=1,
        value=dias_atual, key=f"{prefixo}_dias",
        help="Vazio = usa a validade mais comum do mesmo tipo de equipamento.")
    return dados


def _completar_validade(dados: dict[str, Any], dataframe: pd.DataFrame) -> dict[str, Any]:
    if dados.get("frequencia_calibracao") is None:
        dados["frequencia_calibracao"] = validade_por_tipo(dataframe).get(
            str(dados.get("descricao") or "").strip().upper())
    return dados


def _resumo_calculo(dados: Mapping[str, Any]) -> str:
    try:
        proxima = proxima_calibracao(dados["data_calibracao"], int(dados["frequencia_calibracao"]))
    except (TypeError, ValueError):
        return ""
    if proxima is None:
        return "Sem data de calibração: fica como “SEM PRÓXIMA CALIBRAÇÃO”."
    return (f"Próxima calibração: {proxima:%d/%m/%Y} · status "
            f"{classificar_vencimento(proxima)}.")


def _form_novo_equipamento(dataframe: pd.DataFrame, usuario: dict[str, Any]) -> None:
    with st.expander("Novo equipamento", icon=":material/add_circle:"):
        with st.form("cal_novo_form", border=False):
            numero = st.text_input("Número do equipamento", key="cal_novo_numero")
            dados = _campos_equipamento(dataframe, "cal_novo")
            st.caption("A próxima calibração e o status são calculados: data da "
                       "calibração + validade.")
            if not st.form_submit_button("Cadastrar equipamento", type="primary",
                                         icon=":material/save:"):
                return
        dados = _completar_validade({**dados, "numero_equipamento": numero}, dataframe)
        try:
            gravado = criar_equipamento(dados, usuario["email"])
        except (SQLAlchemyError, ValueError, PermissionError) as erro:
            exibir_erro_operacao(logger, "Falha ao cadastrar equipamento.",
                                 "Não foi possível cadastrar o equipamento", erro)
            return
        st.session_state["cal_mensagem"] = (f"Equipamento {gravado} cadastrado. "
                                            + _resumo_calculo(dados))
        recarregar()


def _form_editar_equipamento(dataframe: pd.DataFrame, codigo: str,
                             usuario: dict[str, Any]) -> None:
    linha = dataframe[dataframe["Código Normalizado"] == codigo]
    if linha.empty:
        return
    atual = {coluna: linha.iloc[0].get(rotulo) for coluna, rotulo in COLUNAS_EQUIPAMENTO.items()}
    if isinstance(atual.get("proxima_calibracao"), pd.Timestamp) and not \
            _numero_dias(atual.get("frequencia_calibracao")):
        data = pd.to_datetime(atual.get("data_calibracao") or None, errors="coerce")
        if not pd.isna(data):  # importados sem validade: deduz da próxima calibração
            atual["frequencia_calibracao"] = (atual["proxima_calibracao"] - data).days
    with st.expander("Editar equipamento", icon=":material/edit:"):
        with st.form(f"cal_editar_form_{codigo}", border=False):
            dados = _campos_equipamento(dataframe, f"cal_ed_{codigo}", atual)
            motivo = st.text_input("Motivo da alteração", key=f"cal_ed_{codigo}_motivo")
            if not st.form_submit_button("Salvar alterações", type="primary",
                                         icon=":material/save:"):
                return
        dados = _completar_validade(dados, dataframe)
        try:
            total = atualizar_equipamento(codigo, dados, usuario["email"], motivo=motivo)
        except (SQLAlchemyError, ValueError, PermissionError) as erro:
            exibir_erro_operacao(logger, "Falha ao editar equipamento.",
                                 "Não foi possível salvar o equipamento", erro)
            return
        st.session_state["cal_mensagem"] = (
            f"{total} campo(s) alterado(s). {_resumo_calculo(dados)}" if total
            else "Nada mudou.")
        recarregar()


def _gerar_tela_equipamentos(
    dataframe: pd.DataFrame,
    usuario: dict[str, Any],
) -> None:
    filtrado = _filtrar_equipamentos(dataframe, "equipamentos_cal")
    if filtrado.empty:
        st.info("Nenhum equipamento corresponde aos filtros atuais.")
        return
    contexto_filtros = {
        "Número Equipamento": st.session_state.get("equipamentos_cal_numero", ""),
        "Descrição": st.session_state.get("equipamentos_cal_descricao", ""),
        "Setor": st.session_state.get("equipamentos_cal_setor", "Todos"),
        "Fabricante": st.session_state.get("equipamentos_cal_fabricante", "Todos"),
        "Status Calibração": st.session_state.get(
            "equipamentos_cal_status_cal",
            "Todos",
        ),
        "Status Equipamento": st.session_state.get(
            "equipamentos_cal_status_equip",
            "Todos",
        ),
        "Local de Uso": st.session_state.get("equipamentos_cal_local", "Todos"),
    }
    st.caption(f"{len(filtrado)} equipamento(s) encontrado(s).")
    st.dataframe(
        colorir(filtrado.drop(columns=["Código Normalizado"], errors="ignore"),
                {"Status Calibração": _COR_STATUS_CAL}),
        hide_index=True,
        width="stretch",
    )
    st.download_button(
        "Exportar equipamentos para Excel",
        exportar_excel_calibracao(
            filtrado,
            "Equipamentos",
            contexto_filtros,
        ),
        "equipamentos_calibracao.xlsx",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        key="exportar_equipamentos_cal",
    )
    if dataframe.empty:
        return
    equipamentos_disponiveis = dataframe[
        ["Nº Equipamento", "Descrição", "Código Normalizado"]
    ].copy()
    equipamentos_disponiveis["Opção"] = (
        equipamentos_disponiveis["Nº Equipamento"].astype(str)
        + " — "
        + equipamentos_disponiveis["Descrição"].astype(str)
    )
    opcoes = dict(
        zip(
            equipamentos_disponiveis["Opção"],
            equipamentos_disponiveis["Código Normalizado"],
        )
    )
    escolha = st.selectbox(
        "Abrir equipamento para ver detalhes e histórico",
        list(opcoes),
        key="equipamento_cal_historico",
    )
    selecionado = dataframe[
        dataframe["Código Normalizado"] == opcoes[escolha]
    ].drop(columns=["Código Normalizado"], errors="ignore")
    if tem_permissao(usuario, PERMISSAO_EDITAR):
        _form_editar_equipamento(dataframe, opcoes[escolha], usuario)
    aba_dados, aba_historico = st.tabs(["Equipamento", rotulo_material("📜 Histórico")])
    with aba_dados:
        st.dataframe(
            selecionado.T.rename(columns={selecionado.index[0]: "Valor"}).astype(str),
            width="stretch",
        )
    with aba_historico:
        historico = carregar_historico_equipamento(
            opcoes[escolha],
            usuario["email"],
        )
        if historico.empty:
            st.info("Ainda não há alterações registradas para este equipamento.")
        else:
            st.dataframe(
                _formatar_data_hora_local(historico, "Data"),
                hide_index=True,
                width="stretch",
            )


def _filtrar_por_periodo(
    dataframe: pd.DataFrame,
    inicio: date,
    fim: date,
) -> pd.DataFrame:
    if dataframe.empty or "Data/Hora" not in dataframe:
        return dataframe.copy()
    datas = (
        pd.to_datetime(dataframe["Data/Hora"], errors="coerce", utc=True)
        .dt.tz_convert("America/Sao_Paulo")
        .dt.date
    )
    return dataframe.loc[(datas >= inicio) & (datas <= fim)].copy()


def _formatar_data_hora_local(dataframe: pd.DataFrame, coluna: str) -> pd.DataFrame:
    resultado = dataframe.copy()
    if coluna in resultado and not resultado.empty:
        resultado[coluna] = (
            pd.to_datetime(resultado[coluna], errors="coerce", utc=True)
            .dt.tz_convert("America/Sao_Paulo")
            .dt.strftime("%d/%m/%Y %H:%M:%S")
        )
    return resultado


def _filtrar_valor(
    dataframe: pd.DataFrame,
    coluna: str,
    valor: str,
) -> pd.DataFrame:
    if valor == "Todos" or coluna not in dataframe:
        return dataframe
    return dataframe[dataframe[coluna].astype(str) == valor]


def _gerar_tela_auditoria(usuario: dict[str, Any]) -> None:
    if usuario["perfil"] not in PAPEIS_AUDITORIA:
        st.error("Seu perfil não tem permissão para acessar a auditoria.")
        return
    tipo_auditoria = barra_abas(["Alterações por campo", "Eventos do sistema"],
                                "cal_auditoria")
    chave_paginacao = (
        "pagina_auditoria_cal_alteracoes"
        if tipo_auditoria == "Alterações por campo"
        else "pagina_auditoria_cal_eventos"
    )
    limite, deslocamento = parametros_paginacao(chave_paginacao)
    try:
        if tipo_auditoria == "Alterações por campo":
            dados = carregar_auditoria_alteracoes(
                usuario["email"],
                limite,
                deslocamento,
            )
        else:
            dados = carregar_auditoria_eventos(
                usuario["email"],
                limite,
                deslocamento,
            )
    except (SQLAlchemyError, PermissionError) as erro:
        exibir_erro_operacao(
            logger,
            "Falha ao consultar auditoria de calibração.",
            "Não foi possível carregar a auditoria",
            erro,
        )
        return
    dados, tem_proxima = separar_pagina(dados)

    data_fim = date.today()
    data_inicio = data_fim - timedelta(days=365)
    periodo = st.date_input(
        "Período",
        value=(data_inicio, data_fim),
        key="periodo_auditoria_cal",
    )
    if not isinstance(periodo, tuple) or len(periodo) != 2:
        st.info("Selecione a data inicial e final para filtrar a auditoria.")
        return
    inicio, fim = periodo
    if inicio > fim:
        st.warning("A data inicial deve ser anterior à data final.")
        return

    if tipo_auditoria == "Alterações por campo":
        filtrado = _filtrar_por_periodo(dados, inicio, fim)
        contexto_exportacao: dict[str, Any] = {
            "Origem": tipo_auditoria,
            "Período": f"{inicio.isoformat()} a {fim.isoformat()}",
            "Página": st.session_state[chave_paginacao],
        }
        filtros = st.columns(3)
        for coluna, rotulo in (
            ("Usuário", "Usuário"),
            ("Equipamento", "Equipamento"),
            ("Campo Alterado", "Campo"),
            ("Tipo de Alteração", "Tipo de Alteração"),
        ):
            valores = (
                ["Todos", *sorted(filtrado[coluna].dropna().astype(str).unique())]
                if coluna in filtrado
                else ["Todos"]
            )
            indice = (
                ("Usuário", "Equipamento", "Campo Alterado", "Tipo de Alteração")
                .index(coluna)
            )
            escolha = filtros[indice % len(filtros)].selectbox(
                rotulo,
                valores,
                key=f"filtro_auditoria_cal_{coluna}",
            )
            contexto_exportacao[rotulo] = escolha
            filtrado = _filtrar_valor(filtrado, coluna, escolha)
        alteracoes_exibicao = _formatar_data_hora_local(filtrado, "Data/Hora")
        st.caption(
            f"{len(filtrado)} alteração(ões) nesta página; "
            "os filtros são aplicados ao bloco carregado."
        )
        if alteracoes_exibicao.empty:
            st.info("Não há alterações com o período e filtros selecionados.")
        else:
            st.dataframe(
                alteracoes_exibicao,
                hide_index=True,
                width="stretch",
            )
        exibir_controles_paginacao(chave_paginacao, tem_proxima)
        exportacoes = st.columns(2)
        exportacoes[0].download_button(
            "Exportar alterações para Excel",
            exportar_dataframe_excel(
                alteracoes_exibicao,
                "Auditoria",
                contexto_exportacao,
            ),
            "auditoria_calibracao.xlsx",
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            key="exportar_auditoria_cal_excel",
        )
        exportacoes[1].download_button(
            "Exportar alterações para CSV",
            exportar_dataframe_csv(alteracoes_exibicao, contexto_exportacao),
            "auditoria_calibracao.csv",
            "text/csv",
            key="exportar_auditoria_cal_csv",
        )
    else:
        filtrado_eventos = _filtrar_por_periodo(dados, inicio, fim)
        contexto_exportacao = {
            "Origem": tipo_auditoria,
            "Período": f"{inicio.isoformat()} a {fim.isoformat()}",
            "Página": st.session_state[chave_paginacao],
        }
        filtros_eventos = st.columns(3)
        for coluna, rotulo in (
            ("Usuário", "Usuário"),
            ("Equipamento", "Equipamento"),
            ("Tipo de Evento", "Tipo de Alteração"),
        ):
            valores = (
                ["Todos", *sorted(filtrado_eventos[coluna].dropna().astype(str).unique())]
                if coluna in filtrado_eventos
                else ["Todos"]
            )
            escolha = filtros_eventos[
                ("Usuário", "Equipamento", "Tipo de Evento").index(coluna)
            ].selectbox(
                rotulo,
                valores,
                key=f"filtro_eventos_cal_{coluna}",
            )
            contexto_exportacao[rotulo] = escolha
            filtrado_eventos = _filtrar_valor(
                filtrado_eventos,
                coluna,
                escolha,
            )
        eventos_exibicao = _formatar_data_hora_local(
            filtrado_eventos,
            "Data/Hora",
        )
        st.caption(
            f"{len(filtrado_eventos)} evento(s) nesta página; "
            "os filtros são aplicados ao bloco carregado."
        )
        if eventos_exibicao.empty:
            st.info("Não há eventos com o período e filtros selecionados.")
        else:
            st.dataframe(
                eventos_exibicao,
                hide_index=True,
                width="stretch",
            )
        exibir_controles_paginacao(chave_paginacao, tem_proxima)
        exportacoes = st.columns(2)
        exportacoes[0].download_button(
            "Exportar eventos para Excel",
            exportar_dataframe_excel(
                eventos_exibicao,
                "Eventos",
                contexto_exportacao,
            ),
            "eventos_auditoria_calibracao.xlsx",
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            key="exportar_eventos_cal_excel",
        )
        exportacoes[1].download_button(
            "Exportar eventos para CSV",
            exportar_dataframe_csv(eventos_exibicao, contexto_exportacao),
            "eventos_auditoria_calibracao.csv",
            "text/csv",
            key="exportar_eventos_cal_csv",
        )


def gerar_dashboard(dataframe: pd.DataFrame) -> None:
    gerar_dashboard_calibracao(dataframe)


def gerar_alertas(dataframe: pd.DataFrame) -> None:
    gerar_alertas_calibracao(dataframe)


def gerar_relatorios(dataframe: pd.DataFrame) -> None:
    gerar_relatorio_calibracao(dataframe)


SECAO_DASHBOARD = "📊 Dashboard"
SECAO_EQUIPAMENTOS = "📏 Equipamentos"
SECAO_ALERTAS = "🚨 Alertas"
SECAO_CERTIFICADOS = "📄 Certificados"
SECAO_RELATORIOS = "🧾 Relatórios"
SECAO_MSA = "📐 MSA"
SECAO_IMPORTAR = "📥 Importar"
SECAO_AUDITORIA = "📜 Auditoria"
SECOES_COM_EQUIPAMENTOS = (SECAO_DASHBOARD, SECAO_EQUIPAMENTOS, SECAO_ALERTAS,
                           SECAO_RELATORIOS)


@st.cache_data(ttl=600, max_entries=8, show_spinner=False)
def _equipamentos_em_cache(database_url: str, versao: tuple, email: str,
                           hoje: date) -> pd.DataFrame:
    # versao/hoje só entram na chave: mudam a cada importação e virada de dia.
    return carregar_equipamentos(email)


@st.cache_data(ttl=600, max_entries=8, show_spinner=False)
def _certificados_em_cache(database_url: str, versao: tuple, email: str) -> pd.DataFrame:
    return resumo_certificados(listar_analises_certificados(email, limite=1000))


def _versao() -> tuple:
    return versao_dados_calibracao()


def secoes_calibracao(usuario: dict[str, Any]) -> list[str]:
    secoes = [SECAO_DASHBOARD, SECAO_EQUIPAMENTOS, SECAO_ALERTAS]
    if tem_permissao(usuario, "certificados.ver"):
        secoes.append(SECAO_CERTIFICADOS)
    secoes.append(SECAO_RELATORIOS)
    if tem_permissao(usuario, "msa.ver"):
        secoes.append(SECAO_MSA)
    if tem_permissao(usuario, "calibracao.importar"):
        secoes.append(SECAO_IMPORTAR)
    if usuario["perfil"] in PAPEIS_AUDITORIA:
        secoes.append(SECAO_AUDITORIA)
    return secoes


def _gerar_tela_importacao(usuario: dict[str, Any]) -> None:
    arquivo = st.file_uploader(
        "Importe a planilha Excel com a aba CAL",
        type=["xlsx", "xlsm"],
        max_upload_size=MAX_SPREADSHEET_FILE_MB,
        key="arquivo_gestao_calibracao",
    )
    if arquivo is None:
        st.caption("A importação atualiza os equipamentos existentes e registra cada "
                   "alteração na auditoria.")
        return
    conteudo = arquivo.getvalue()
    importacao_id = f"{arquivo.name}:{len(conteudo)}:{hashlib.sha256(conteudo).hexdigest()}"
    if st.session_state.get("_importacao_calibracao_id") != importacao_id:
        try:
            resultado_importacao = importar_planilha_cal(conteudo, usuario["email"])
        except ErroEstruturaCalibracao as erro:
            logger.exception("Estrutura inválida ao importar calibração.")
            st.error("A estrutura da aba CAL foi alterada.")
            st.caption(str(erro))
        except SQLAlchemyError:
            logger.exception("Falha ao importar a planilha de calibração.")
            st.error(
                "Não foi possível salvar a importação de calibração. "
                "Tente novamente ou contate o suporte."
            )
        except (ValueError, OSError, TypeError, KeyError, PermissionError) as erro:
            exibir_erro_operacao(
                logger,
                "Falha ao importar a planilha de calibração.",
                "Não foi possível importar a planilha de calibração",
                erro,
            )
        else:
            st.session_state["_importacao_calibracao_id"] = importacao_id
            st.session_state["_resultado_importacao_calibracao"] = resultado_importacao
    resultado_importacao = st.session_state.get("_resultado_importacao_calibracao")
    if resultado_importacao and st.session_state.get("_importacao_calibracao_id") == importacao_id:
        st.success(
            "Importação concluída: "
            f"{resultado_importacao['novos']} novo(s), "
            f"{resultado_importacao['atualizados']} atualizado(s), "
            f"{resultado_importacao['inalterados']} sem alteração."
        )


ABA_CERT_RESULTADOS = "📊 Resultados"
ABA_CERT_ANALISAR = "🔬 Analisar PDF"
ABA_CERT_CRITERIOS = "📐 Critérios"


def _gerar_tela_certificados(usuario: dict[str, Any]) -> None:
    abas = [ABA_CERT_RESULTADOS]
    if tem_permissao(usuario, "certificados.analisar"):
        abas.append(ABA_CERT_ANALISAR)
    abas.append(ABA_CERT_CRITERIOS)
    aba = barra_abas(abas, "cal_certificados")
    with area_secao("cal_certificados", aba):
        if aba == ABA_CERT_ANALISAR:
            render_analisador(usuario)
        elif aba == ABA_CERT_CRITERIOS:
            render_criterios()
        else:
            _resultados_certificados(usuario)


def _resultados_certificados(usuario: dict[str, Any]) -> None:
    try:
        resumo = _certificados_em_cache(url_configurada(), _versao(), usuario["email"])
    except (SQLAlchemyError, PermissionError) as erro:
        exibir_erro_operacao(
            logger,
            "Falha ao consultar certificados de calibração.",
            "Não foi possível carregar os certificados",
            erro,
        )
        return
    if resumo.empty:
        st.info("Ainda não há certificados analisados."
                + (f" Envie os PDFs em “{sem_emoji(ABA_CERT_ANALISAR)}”."
                   if tem_permissao(usuario, "certificados.analisar") else ""))
        return
    contagem = resumo["Categoria"].value_counts()
    total = len(resumo)
    aprovados = int(contagem.get("Aprovado", 0))
    reprovados = int(contagem.get("Reprovado", 0))
    revisao = int(contagem.get("Revisão", 0) + contagem.get("Não analisado", 0))
    kpis([
        {"icone": "📄", "rotulo": "Certificados analisados", "valor": total,
         "contexto": "últimas 1.000 análises"},
        {"icone": "🟢", "rotulo": "Aprovados", "valor": aprovados,
         "contexto": f"{numero_br(aprovados / total * 100)}% do total",
         "progresso": aprovados / total, "tom": "bom"},
        {"icone": "🔴", "rotulo": "Reprovados", "valor": reprovados,
         "contexto": "instrumento fora dos limites", "tom": "alerta" if reprovados else "bom"},
        {"icone": "🟡", "rotulo": "Revisão manual", "valor": revisao,
         "contexto": "critério ou leitura a conferir", "tom": "atencao" if revisao else None},
    ])
    st.plotly_chart(figura_certificados_mes(resumo), width="stretch", config=CONFIG_PLOTLY)

    filtro = st.pills("Resultado", list(CATEGORIAS_CERTIFICADO), selection_mode="multi",
                      key="cal_cert_filtro", label_visibility="collapsed")
    tabela = resumo[resumo["Categoria"].isin(filtro)] if filtro else resumo
    exibicao = tabela.drop(columns=["id", "Categoria"])
    evento = st.dataframe(
        colorir_coluna(exibicao, "Resultado", tabela["Categoria"].map(_COR_CERTIFICADO)),
        hide_index=True,
        width="stretch",
        on_select="rerun",
        selection_mode="single-row",
        key="cal_cert_tabela",
        column_config={
            "Data/Hora": st.column_config.DatetimeColumn(format="DD/MM/YYYY HH:mm"),
        },
    )
    linhas = evento.selection.rows if evento is not None else []
    if not linhas:
        st.caption("Selecione uma linha para ver a análise completa e baixar o PDF.")
        return
    escolhido = tabela.iloc[linhas[0]]
    try:
        analise = carregar_analise_certificado(int(escolhido["id"]), usuario["email"])
    except (SQLAlchemyError, PermissionError, ValueError) as erro:
        exibir_erro_operacao(logger, "Falha ao abrir o certificado.",
                             "Não foi possível abrir o certificado", erro)
        return
    st.download_button(
        f"Baixar {analise['nome_arquivo']}",
        analise["conteudo_pdf"],
        file_name=analise["nome_arquivo"],
        mime="application/pdf",
        key="cal_cert_baixar",
        icon=material("download"),
    )
    with st.expander("Resultado completo da análise"):
        st.json(analise["resultado"])
    if not analise["medicoes"].empty:
        with st.expander("Medições extraídas"):
            st.dataframe(analise["medicoes"], hide_index=True, width="stretch")


@st.fragment
def _conteudo_calibracao(usuario: dict[str, Any]) -> None:
    secoes = secoes_calibracao(usuario)
    secao = barra_abas(secoes, "calibracao", gestao=(SECAO_IMPORTAR, SECAO_AUDITORIA))
    with area_secao("calibracao", secao):
        if secao == SECAO_IMPORTAR:
            _gerar_tela_importacao(usuario)
            return
        if secao == SECAO_AUDITORIA:
            _gerar_tela_auditoria(usuario)
            return
        if secao == SECAO_CERTIFICADOS:
            _gerar_tela_certificados(usuario)
            return
        if secao == SECAO_MSA:
            tela_msa(usuario)
            return
        try:
            dataframe = _equipamentos_em_cache(
                url_configurada(), _versao(), usuario["email"], date.today()
            )
        except (SQLAlchemyError, PermissionError) as erro:
            exibir_erro_operacao(
                logger,
                "Falha ao consultar equipamentos de calibração.",
                "Não foi possível carregar o histórico de calibração",
                erro,
            )
            return
        mensagem = st.session_state.pop("cal_mensagem", None)
        if mensagem:
            st.success(mensagem, icon=":material/check_circle:")
        if secao == SECAO_EQUIPAMENTOS and tem_permissao(usuario, PERMISSAO_EDITAR):
            _form_novo_equipamento(dataframe, usuario)
        if dataframe.empty:
            st.info("Ainda não há equipamentos cadastrados; importe uma planilha com a aba CAL"
                    + (f" em “{sem_emoji(SECAO_IMPORTAR)}”." if SECAO_IMPORTAR in secoes else "."))
            return
        if secao == SECAO_DASHBOARD:
            gerar_dashboard(dataframe)
        elif secao == SECAO_EQUIPAMENTOS:
            _gerar_tela_equipamentos(dataframe, usuario)
        elif secao == SECAO_ALERTAS:
            gerar_alertas(dataframe)
        elif secao == SECAO_RELATORIOS:
            gerar_relatorios(dataframe)


def render_gestao_calibracao(usuario: dict[str, Any]) -> None:
    _conteudo_calibracao(usuario)


__all__ = [
    "ErroEstruturaCalibracao",
    "calcular_dias_restantes",
    "carregar_calibracao",
    "classificar_vencimento",
    "exportar_excel_calibracao",
    "gerar_alertas",
    "gerar_alertas_calibracao",
    "gerar_dashboard",
    "gerar_dashboard_calibracao",
    "gerar_relatorios",
    "gerar_relatorio_calibracao",
    "importar_planilha_cal",
    "normalizar_codigo",
    "render_gestao_calibracao",
    "validar_estrutura_cal",
]
