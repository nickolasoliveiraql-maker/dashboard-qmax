import csv
import io
import re
import zipfile

import openpyxl
import pandas as pd
from pyxlsb import open_workbook

from config.settings import (
    MAX_SPREADSHEET_CELLS,
    MAX_SPREADSHEET_COLUMNS,
    MAX_SPREADSHEET_FILE_MB,
    MAX_SPREADSHEET_ROWS,
    MAX_SPREADSHEET_UNCOMPRESSED_MB,
)
from core.text_utils import chave_coluna


def _conteudo_limitado(arquivo) -> bytes:
    conteudo = arquivo.getvalue()
    limite = MAX_SPREADSHEET_FILE_MB * 1024 * 1024
    if len(conteudo) > limite:
        raise ValueError(
            f"O arquivo excede o limite de {MAX_SPREADSHEET_FILE_MB} MB."
        )
    return conteudo


_ESTILOS = "xl/styles.xml"
_FILL_VAZIO = re.compile(rb"<fill\s*/>|<fill>\s*</fill>")
_FILL_NEUTRO = b'<fill><patternFill patternType="none"/></fill>'


def reparar_estilos_xlsx(conteudo: bytes) -> bytes | None:
    """Cópia do .xlsx com o preenchimento vazio (``<fill/>``) trocado por um
    neutro, ou None se não houver o que reparar.

    Alguns sistemas (ex.: exportação do FTQ Online) gravam ``<fill/>`` no
    styles.xml, que o Excel aceita e o openpyxl recusa. Só esse trecho muda:
    valores, datas e formatos das células continuam iguais."""
    try:
        with zipfile.ZipFile(io.BytesIO(conteudo)) as origem:
            if _ESTILOS not in origem.namelist():
                return None
            estilos = origem.read(_ESTILOS)
            reparado, trocas = _FILL_VAZIO.subn(_FILL_NEUTRO, estilos)
            if not trocas:
                return None
            saida = io.BytesIO()
            with zipfile.ZipFile(saida, "w", zipfile.ZIP_DEFLATED) as destino:
                for item in origem.infolist():
                    dados = reparado if item.filename == _ESTILOS else origem.read(item)
                    destino.writestr(item, dados)
    except zipfile.BadZipFile:
        return None
    return saida.getvalue()


def validar_planilha_conteudo(conteudo: bytes, nome: str) -> None:
    nome = str(nome or "").lower()
    if not nome.endswith((".xlsx", ".xlsm", ".xlsb")):
        raise ValueError("Formato de planilha não suportado.")

    if len(conteudo) > MAX_SPREADSHEET_FILE_MB * 1024 * 1024:
        raise ValueError(
            f"O arquivo excede o limite de {MAX_SPREADSHEET_FILE_MB} MB."
        )
    limite_expandido = MAX_SPREADSHEET_UNCOMPRESSED_MB * 1024 * 1024
    try:
        with zipfile.ZipFile(io.BytesIO(conteudo)) as pacote:
            if sum(item.file_size for item in pacote.infolist()) > limite_expandido:
                raise ValueError(
                    "A planilha excede o limite de conteúdo expandido de "
                    f"{MAX_SPREADSHEET_UNCOMPRESSED_MB} MB."
                )
    except zipfile.BadZipFile as erro:
        raise ValueError("O arquivo não é uma planilha Excel válida.") from erro

    total_linhas = 0
    total_celulas = 0
    limite_celulas = MAX_SPREADSHEET_CELLS
    limite_linhas = MAX_SPREADSHEET_ROWS
    limite_colunas = MAX_SPREADSHEET_COLUMNS

    if nome.endswith(".xlsb"):
        workbook = open_workbook(io.BytesIO(conteudo))
        try:
            for nome_aba in workbook.sheets:
                with workbook.get_sheet(nome_aba) as worksheet:
                    for linha in worksheet.rows():
                        total_linhas += 1
                        total_celulas += len(linha)
                        maior_coluna = max(
                            (celula.c for celula in linha),
                            default=0,
                        )
                        if maior_coluna > limite_colunas:
                            raise ValueError(
                                f"A planilha excede o limite de {limite_colunas} "
                                "colunas."
                            )
                        if (
                            total_linhas > limite_linhas
                            or total_celulas > limite_celulas
                        ):
                            raise ValueError(
                                "A planilha excede os limites de linhas ou células."
                            )
        finally:
            workbook.close()
        return

    workbook = openpyxl.load_workbook(
        io.BytesIO(conteudo),
        read_only=True,
        data_only=True,
    )
    try:
        for worksheet in workbook.worksheets:
            if (
                worksheet.max_column is not None
                and worksheet.max_column > limite_colunas
            ):
                raise ValueError(
                    f"A planilha excede o limite de {limite_colunas} colunas."
                )
            if (
                worksheet.max_row is not None
                and worksheet.max_row + total_linhas > limite_linhas
            ):
                raise ValueError(
                    f"A planilha excede o limite de {limite_linhas} linhas."
                )
            for linha in worksheet.iter_rows(values_only=True):
                total_linhas += 1
                total_celulas += len(linha)
                if len(linha) > limite_colunas:
                    raise ValueError(
                        f"A planilha excede o limite de {limite_colunas} colunas."
                    )
                if (
                    total_linhas > limite_linhas
                    or total_celulas > limite_celulas
                ):
                    raise ValueError(
                        "A planilha excede os limites de linhas ou células."
                    )
    finally:
        workbook.close()


def validar_planilha_upload(arquivo) -> None:
    nome = str(getattr(arquivo, "name", "") or "upload.xlsx")
    validar_planilha_conteudo(_conteudo_limitado(arquivo), nome)


def tentar_ler_conteudo_do_arquivo(arquivo):
    conteudo = _conteudo_limitado(arquivo)
    nome = str(getattr(arquivo, "name", "") or "").lower()

    if nome.endswith((".csv", ".txt")):
        try:
            texto = conteudo.decode("utf-8-sig")
        except UnicodeDecodeError:
            texto = conteudo.decode("latin-1")

        linhas_validas = []
        numeros_linha_origem = []
        linhas_invalidas = 0
        leitor = csv.reader(io.StringIO(texto, newline=""))
        cabecalho = None
        total_celulas = 0

        for registro in leitor:
            numero_linha = leitor.line_num
            if not registro or not any(campo.strip() for campo in registro):
                continue
            if cabecalho is None:
                cabecalho = registro
                if len(cabecalho) > MAX_SPREADSHEET_COLUMNS:
                    raise ValueError(
                        "O arquivo excede o limite de "
                        f"{MAX_SPREADSHEET_COLUMNS} colunas."
                    )
                linhas_validas.append(registro)
                numeros_linha_origem.append(numero_linha)
                total_celulas += len(registro)
                continue
            if registro[0].startswith(",,,,"):
                continue
            if len(registro) < 2:
                linhas_invalidas += 1
                continue
            if len(registro) > len(cabecalho):
                raise ValueError(
                    f"A linha {numero_linha} contém mais campos que o cabeçalho."
                )

            registro.extend([""] * (len(cabecalho) - len(registro)))
            linhas_validas.append(registro)
            numeros_linha_origem.append(numero_linha)
            total_celulas += len(registro)
            if len(linhas_validas) - 1 > MAX_SPREADSHEET_ROWS:
                raise ValueError(
                    f"O arquivo excede o limite de {MAX_SPREADSHEET_ROWS} linhas."
                )
            if total_celulas > MAX_SPREADSHEET_CELLS:
                raise ValueError(
                    f"O arquivo excede o limite de {MAX_SPREADSHEET_CELLS} células."
                )

        if cabecalho is None:
            raise ValueError("O arquivo carregado está vazio.")
        if len(linhas_validas) < 2:
            raise ValueError(
                "Não foi possível localizar a tabela FORMS no arquivo CSV/TXT."
            )

        buffer = io.StringIO(newline="")
        escritor = csv.writer(buffer)
        escritor.writerows(linhas_validas)
        dataframe = pd.read_csv(io.StringIO(buffer.getvalue()))
        dataframe.columns = [str(coluna).strip() for coluna in dataframe.columns]
        dataframe.index = numeros_linha_origem[1:]
        return dataframe, linhas_invalidas

    if nome.endswith(".xls") and not nome.endswith((".xlsx", ".xlsm")):
        raise ValueError(
            "O formato .xls não permite ignorar fórmulas com segurança. "
            "Salve a planilha como .xlsx ou .xlsm e carregue novamente."
        )

    if nome.endswith((".xlsx", ".xlsm")):
        validar_planilha_upload(arquivo)
        workbook = openpyxl.load_workbook(
            io.BytesIO(conteudo),
            read_only=True,
            data_only=True,
        )
        try:
            planilha_forms = next(
                (
                    sheet
                    for sheet in workbook.sheetnames
                    if chave_coluna(sheet) == "FORMS"
                ),
                None,
            )
            if planilha_forms is None:
                raise ValueError("A aba FORMS não foi encontrada no arquivo Excel.")

            worksheet = workbook[planilha_forms]
            linhas = []
            for linha in worksheet.iter_rows(values_only=True):
                linhas.append(list(linha))
        finally:
            workbook.close()

        header_row = None
        for idx, valores in enumerate(linhas[:30]):
            normalizados = [chave_coluna(valor) for valor in valores]
            tem_nome = any("NOME" in valor for valor in normalizados)
            tem_registro = any("REGISTRO" in valor for valor in normalizados)
            tem_status = any("STATUS" in valor for valor in normalizados)
            tem_mes = any("MES" in valor for valor in normalizados)
            if tem_nome and tem_registro and (tem_status or tem_mes):
                header_row = idx
                break

        if header_row is None:
            raise ValueError("Não foi possível localizar o cabeçalho da aba FORMS.")

        cabecalhos = [
            str(valor).strip() if valor is not None else f"Unnamed: {idx}"
            for idx, valor in enumerate(linhas[header_row])
        ]
        dataframe = pd.DataFrame(
            linhas[header_row + 1 :],
            columns=cabecalhos,
        )
        dataframe.index = list(
            range(
                header_row + 2,
                header_row + 2 + len(dataframe),
            )
        )

        if dataframe.empty:
            raise ValueError("A planilha FORMS está vazia.")
        return dataframe, 0

    raise ValueError(
        "Formato de arquivo não suportado. Envie CSV, TXT ou Excel (.xlsx/.xlsm)."
    )


def letra_coluna_excel(indice):
    letra = ""
    while indice >= 0:
        indice, resto = divmod(indice, 26)
        letra = chr(ord("A") + resto) + letra
        indice -= 1
    return letra


def ler_excel_bruto(arquivo, engine):
    conteudo = arquivo.getvalue()
    return pd.ExcelFile(io.BytesIO(conteudo), engine=engine)
