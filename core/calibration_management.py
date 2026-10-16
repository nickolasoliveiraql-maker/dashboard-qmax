from __future__ import annotations

from datetime import date, datetime, timedelta
from io import BytesIO
import logging
import re
import unicodedata
import warnings
from collections import Counter
from typing import Any, Iterable

import openpyxl
import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
import streamlit as st
from openpyxl.utils.datetime import from_excel
from pypdf import PdfWriter
from pypdf.generic import (
    DecodedStreamObject,
    DictionaryObject,
    NameObject,
)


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


class ErroEstruturaCalibracao(ValueError):
    pass


def _normalizar_cabecalho(valor: Any) -> str:
    if valor is None:
        return ""
    texto = unicodedata.normalize("NFKD", str(valor))
    texto = "".join(caractere for caractere in texto if not unicodedata.combining(caractere))
    texto = texto.replace("º", " ").replace("°", " ")
    return " ".join(re.sub(r"[^A-Z0-9]+", " ", texto.upper()).split())


def normalizar_codigo(codigo: Any) -> str:
    if codigo is None or pd.isna(codigo):
        return ""
    return re.sub(r"[\s-]+", "", str(codigo)).upper()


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
        convertido = pd.to_datetime(texto, dayfirst=True, errors="coerce")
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


def _exibir_kpi(coluna: Any, titulo: str, valor: Any, ajuda: str | None = None) -> None:
    coluna.metric(titulo, valor, help=ajuda)


def gerar_dashboard_calibracao(dataframe: pd.DataFrame) -> None:
    if dataframe.empty:
        st.info("A aba CAL não contém equipamentos para apresentar.")
        return

    ativo = _equipamentos_ativos(dataframe)
    total_ativos = int(ativo.sum())
    retirados = int(
        dataframe["Status Equipamento"]
        .astype(str)
        .map(_normalizar_cabecalho)
        .eq("RETIRADO DE USO")
        .sum()
    )
    vencidos = dataframe["Status Calibração"].eq("VENCIDO")
    a_vencer = dataframe["Status Calibração"].eq("A VENCER")
    no_prazo = dataframe["Status Calibração"].eq("NO PRAZO")
    equipamentos_ok = int((ativo & no_prazo).sum())
    conformidade = equipamentos_ok / total_ativos * 100 if total_ativos else 0.0
    fabricantes_indefinidos = int(
        dataframe["Fabricante"].astype(str).eq("Não Definido").sum()
    )
    sem_data = int(dataframe["Próxima Calibração"].isna().sum())
    duplicados_mask = (
        dataframe["Código Normalizado"].ne("")
        & dataframe["Código Normalizado"].duplicated(keep=False)
    )
    duplicados = int(duplicados_mask.sum())

    kpis = st.columns(6)
    _exibir_kpi(kpis[0], "Total Equipamentos", len(dataframe))
    _exibir_kpi(kpis[1], "No Prazo", int(no_prazo.sum()))
    _exibir_kpi(kpis[2], "A Vencer (30 dias)", int(a_vencer.sum()))
    _exibir_kpi(kpis[3], "Vencidos", int(vencidos.sum()))
    _exibir_kpi(kpis[4], "Retirados de Uso", retirados)
    _exibir_kpi(kpis[5], "Conformidade", f"{conformidade:.1f}%")

    extras = st.columns(3)
    _exibir_kpi(extras[0], "Fabricantes Não Definidos", fabricantes_indefinidos)
    _exibir_kpi(extras[1], "Sem Próxima Calibração", sem_data)
    _exibir_kpi(extras[2], "Equipamentos Duplicados", duplicados)

    setor, fabricante = st.columns(2)
    por_setor = _top_contagens(dataframe, "Setor", 20)
    por_fabricante = _top_contagens(dataframe, "Fabricante", 20)
    setor.write("Equipamentos por Setor")
    setor.plotly_chart(
        px.bar(por_setor, x="Quantidade", y="Setor", orientation="h"),
        use_container_width=True,
    )
    fabricante.write("Equipamentos por Fabricante")
    fabricante.plotly_chart(
        px.bar(por_fabricante, x="Quantidade", y="Fabricante", orientation="h"),
        use_container_width=True,
    )

    vencimentos = dataframe.loc[
        dataframe["Próxima Calibração"].notna(),
        ["Próxima Calibração"],
    ].copy()
    if vencimentos.empty:
        st.info("Não há datas de calibração disponíveis para o gráfico mensal.")
    else:
        vencimentos["Mês"] = vencimentos["Próxima Calibração"].dt.to_period("M").dt.to_timestamp()
        vencimentos = (
            vencimentos.groupby("Mês")
            .size()
            .rename("Equipamentos")
            .reset_index()
            .sort_values("Mês")
        )
        st.subheader("Vencimentos por Mês")
        st.plotly_chart(
            px.bar(vencimentos, x="Mês", y="Equipamentos"),
            use_container_width=True,
        )

    extra_esquerda, extra_direita = st.columns(2)
    extra_esquerda.subheader("Top 10 Equipamentos por Tipo")
    extra_esquerda.plotly_chart(
        px.bar(
            _top_contagens(dataframe, "Descrição"),
            x="Quantidade",
            y="Descrição",
            orientation="h",
        ),
        use_container_width=True,
    )
    extra_direita.subheader("Top 10 Setores com mais Equipamentos")
    extra_direita.plotly_chart(
        px.bar(
            _top_contagens(dataframe, "Setor"),
            x="Quantidade",
            y="Setor",
            orientation="h",
        ),
        use_container_width=True,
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


def exportar_excel_calibracao(dataframe: pd.DataFrame, nome_aba: str = "Calibracao") -> bytes:
    buffer = BytesIO()
    with pd.ExcelWriter(buffer, engine="openpyxl") as escritor:
        dataframe.drop(columns=["Código Normalizado"], errors="ignore").to_excel(
            escritor,
            index=False,
            sheet_name=nome_aba[:31],
        )
        worksheet = escritor.sheets[nome_aba[:31]]
        worksheet.freeze_panes = "A2"
        worksheet.auto_filter.ref = worksheet.dimensions
        for coluna in worksheet.columns:
            letra = coluna[0].column_letter
            largura = max(
                (len(str(celula.value or "")) for celula in coluna),
                default=10,
            )
            worksheet.column_dimensions[letra].width = min(max(largura + 2, 12), 48)
    return buffer.getvalue()


def _exportar_csv_calibracao(dataframe: pd.DataFrame) -> bytes:
    return dataframe.drop(
        columns=["Código Normalizado"],
        errors="ignore",
    ).to_csv(index=False).encode("utf-8-sig")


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


def gerar_alertas_calibracao(dataframe: pd.DataFrame) -> None:
    categorias = (
        ("🔴 Vencidos", dataframe["Dias Restantes"].lt(0)),
        (
            "🟡 Próximos 30 dias",
            dataframe["Dias Restantes"].between(0, 30, inclusive="both"),
        ),
        (
            "🔵 Próximos 60 dias",
            dataframe["Dias Restantes"].between(31, 60, inclusive="both"),
        ),
    )
    for titulo, mascara in categorias:
        grupo = dataframe.loc[mascara].sort_values(
            "Próxima Calibração",
            na_position="last",
        )
        st.subheader(f"{titulo} — {len(grupo)} equipamento(s)")
        if grupo.empty:
            st.success("Nenhum equipamento nesta categoria.")
            continue
        st.dataframe(
            grupo.drop(columns=["Código Normalizado"], errors="ignore"),
            hide_index=True,
            use_container_width=True,
        )
        st.download_button(
            f"Exportar {titulo}",
            exportar_excel_calibracao(grupo, "Alertas"),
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
    if criterio in {"Vencidos", "A Vencer", "No Prazo"}:
        filtrado = filtrado[filtrado["Status Calibração"] == criterio.upper()]
    elif criterio == "Por Setor":
        setor = st.selectbox(
            "Setor",
            sorted(filtrado["Setor"].astype(str).replace("", "Não Definido").unique()),
            key="relatorio_cal_setor",
        )
        filtrado = filtrado[
            filtrado["Setor"].astype(str).replace("", "Não Definido") == setor
        ]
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

    relatorio = filtrado.reindex(columns=CAMPOS_RELATORIO_CAL)
    if st.button("GERAR REPORT CAL", type="primary", key="gerar_report_cal"):
        st.session_state["_relatorio_cal_gerado"] = relatorio.copy()

    if "_relatorio_cal_gerado" not in st.session_state:
        st.caption("Selecione um filtro e gere o relatório para habilitar as exportações.")
        return

    resultado = st.session_state["_relatorio_cal_gerado"]
    st.caption(f"Relatório pronto: {len(resultado)} registro(s).")
    st.dataframe(resultado, hide_index=True, use_container_width=True)
    downloads = st.columns(3)
    downloads[0].download_button(
        "Excel",
        exportar_excel_calibracao(resultado, "Report CAL"),
        "report_cal.xlsx",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        key="download_report_cal_excel",
    )
    downloads[1].download_button(
        "CSV",
        _exportar_csv_calibracao(resultado),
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


def _gerar_tela_equipamentos(dataframe: pd.DataFrame) -> None:
    filtrado = _filtrar_equipamentos(dataframe, "equipamentos_cal")
    st.caption(f"{len(filtrado)} equipamento(s) encontrado(s).")
    st.dataframe(
        filtrado.drop(columns=["Código Normalizado"], errors="ignore"),
        hide_index=True,
        use_container_width=True,
    )
    st.download_button(
        "Exportar equipamentos para Excel",
        exportar_excel_calibracao(filtrado, "Equipamentos"),
        "equipamentos_calibracao.xlsx",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        key="exportar_equipamentos_cal",
    )


def render_gestao_calibracao() -> None:
    st.markdown("## 📏 Gestão de Calibração")
    arquivo = st.file_uploader(
        "Carregue a planilha Excel com a aba CAL",
        type=["xlsx", "xlsm"],
        key="arquivo_gestao_calibracao",
    )
    if arquivo is None:
        st.info("Carregue a planilha de calibração para abrir o Dashboard, Equipamentos, Alertas e Relatórios.")
        return

    try:
        dataframe = carregar_calibracao(arquivo)
    except ErroEstruturaCalibracao as erro:
        logger.exception("Estrutura inválida ao carregar a gestão de calibração.")
        st.error("A estrutura da aba CAL foi alterada.")
        st.caption(str(erro))
        return
    except (ValueError, OSError, TypeError, KeyError) as erro:
        logger.exception("Erro ao carregar dados da gestão de calibração.")
        st.error(f"Não foi possível abrir a planilha de calibração: {erro}")
        return

    st.success(f"✓ {len(dataframe)} equipamento(s) carregado(s) da aba CAL.")
    menu = st.radio(
        "Menu Gestão de Calibração",
        ["Dashboard", "Equipamentos", "Alertas", "Relatórios"],
        horizontal=True,
        key="menu_gestao_calibracao",
        label_visibility="collapsed",
    )
    if menu == "Dashboard":
        gerar_dashboard_calibracao(dataframe)
    elif menu == "Equipamentos":
        st.subheader("Equipamentos")
        _gerar_tela_equipamentos(dataframe)
    elif menu == "Alertas":
        gerar_alertas_calibracao(dataframe)
    else:
        gerar_relatorio_calibracao(dataframe)


__all__ = [
    "ErroEstruturaCalibracao",
    "calcular_dias_restantes",
    "carregar_calibracao",
    "classificar_vencimento",
    "exportar_excel_calibracao",
    "gerar_alertas_calibracao",
    "gerar_dashboard_calibracao",
    "gerar_relatorio_calibracao",
    "normalizar_codigo",
    "render_gestao_calibracao",
    "validar_estrutura_cal",
]
