from io import BytesIO
import unittest
from unittest.mock import patch

import openpyxl

from core.dashboard_imports import (
    tentar_ler_conteudo_do_arquivo,
    validar_planilha_upload,
)


class UploadedFile(BytesIO):
    def __init__(self, name, content):
        super().__init__(content)
        self.name = name

    def getvalue(self):
        return super().getvalue()


class DashboardImportsTests(unittest.TestCase):
    def test_csv_parser_keeps_quoted_commas_and_multiline_fields(self):
        content = (
            b"Nome,Registro,Descricao\n"
            b"Ana,123,\"linha um,\nlinha dois\"\n"
        )
        dataframe, invalid_rows = tentar_ler_conteudo_do_arquivo(
            UploadedFile("acoes.csv", content)
        )

        self.assertEqual(invalid_rows, 0)
        self.assertEqual(dataframe.loc[3, "Descricao"], "linha um,\nlinha dois")

    def test_csv_parser_preserves_source_line_for_multiline_records(self):
        content = b"Nome,Registro,Descricao\nAna,123,\"linha um\nlinha dois\"\n"
        dataframe, _ = tentar_ler_conteudo_do_arquivo(
            UploadedFile("acoes.csv", content)
        )

        self.assertEqual(dataframe.index.tolist(), [3])

    def test_csv_parser_rejects_excessive_rows_and_columns(self):
        with patch("core.dashboard_imports.MAX_SPREADSHEET_ROWS", 1):
            with self.assertRaisesRegex(ValueError, "limite.*linhas"):
                tentar_ler_conteudo_do_arquivo(
                    UploadedFile("acoes.csv", b"A,B\n1,2\n3,4\n")
                )

        with patch("core.dashboard_imports.MAX_SPREADSHEET_COLUMNS", 2):
            with self.assertRaisesRegex(ValueError, "colunas"):
                tentar_ler_conteudo_do_arquivo(
                    UploadedFile("acoes.csv", b"A,B,C\n1,2,3\n")
                )

    def test_excel_preflight_rejects_excessive_rows(self):
        workbook = openpyxl.Workbook()
        worksheet = workbook.active
        worksheet.append(["A", "B"])
        worksheet.append([1, 2])
        worksheet.append([3, 4])
        buffer = BytesIO()
        workbook.save(buffer)

        with patch("core.dashboard_imports.MAX_SPREADSHEET_ROWS", 2):
            with self.assertRaisesRegex(ValueError, "limite.*linhas"):
                validar_planilha_upload(
                    UploadedFile("acoes.xlsx", buffer.getvalue())
                )

    def test_excel_preflight_enforces_file_size(self):
        workbook = openpyxl.Workbook()
        buffer = BytesIO()
        workbook.save(buffer)

        with patch("core.dashboard_imports.MAX_SPREADSHEET_FILE_MB", 0):
            with self.assertRaisesRegex(ValueError, "excede o limite"):
                validar_planilha_upload(
                    UploadedFile("acoes.xlsx", buffer.getvalue())
                )


if __name__ == "__main__":
    unittest.main()
