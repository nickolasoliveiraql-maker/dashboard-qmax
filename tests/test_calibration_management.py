from datetime import date, datetime
from io import BytesIO
import unittest

import openpyxl
import pandas as pd
from pypdf import PdfReader

from core.calibracao_visual import (
    MESES_FUTUROS,
    MESES_PASSADOS,
    categoria_certificado,
    figura_contagem,
    figura_vencimentos,
    resumo_certificados,
)
from core.ui_kit import AZUL
from core.calibration_management import (
    ErroEstruturaCalibracao,
    CORES_STATUS_CALIBRACAO,
    _pdf_calibracao,
    _filtrar_status_relatorio,
    carregar_calibracao,
    classificar_vencimento,
    exportar_excel_calibracao,
    normalizar_codigo,
    validar_estrutura_cal,
)


def criar_planilha_calibracao(
    proxima_calibracao="=FORMULA_SE_IGNORADA",
    status_formula="=STATUS_IGNORADO",
    incluir_coluna_equipamento=True,
):
    workbook = openpyxl.Workbook()
    worksheet = workbook.active
    worksheet.title = "CAL"
    worksheet.merge_cells("A1:D1")
    worksheet["A1"] = "Gestão de Calibração"
    headers = [
        "NÚMERO\nEQUIPAMENTO",
        "EQUIPAMENTO",
        "DATA CALIBRAÇÃO",
        "PRÓXIMA CALIBRAÇÃO",
        "LOCAL DE USO",
        "SETOR",
        "STATUS CALIBRAÇÃO",
        "CALIBRAÇÃO",
        "FABRICANTE",
        "RASTREABILIDADE",
        "UNIDADE",
        "CAPACIDADE INSTRUMENTO",
        "VALOR DIVISÃO (RESOLUÇÃO)",
        "FAIXA DE USO",
        "STATUS EQUIPAMENTO",
        "FREQUÊNCIA CALIBRAÇÃO",
    ]
    worksheet.append(headers)
    worksheet.append(
        [
            "E-10060",
            "Paquímetro",
            datetime(2025, 1, 1),
            proxima_calibracao,
            "Laboratório",
            "Qualidade",
            status_formula,
            "Externa",
            "-",
            "-",
            "mm",
            "150",
            "0,01",
            "0 a 150",
            "ATIVO",
            "=FORMULA_FREQUENCIA",
        ]
    )
    if incluir_coluna_equipamento:
        worksheet["B2"] = "EQUIPAMENTO"
    apoio = workbook.create_sheet("DADOS APOIO")
    apoio.append(["Dados de apoio"])
    apoio.append(["EQUIPAMENTO", "VALIDADE CALIBRAÇÃO"])
    apoio.append(["Paquímetro", 365])
    buffer = BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


class CalibrationManagementTests(unittest.TestCase):
    def test_normaliza_codigo_ignorando_hifen_espaco_e_caixa(self):
        self.assertEqual(normalizar_codigo("E 10060"), "E10060")
        self.assertEqual(normalizar_codigo("e-10060"), "E10060")
        self.assertEqual(normalizar_codigo("PAQ-001"), "PAQ001")

    def test_classifica_vencimento_nos_limites(self):
        hoje = date(2026, 10, 16)
        self.assertEqual(classificar_vencimento(date(2026, 10, 15), hoje), "VENCIDO")
        self.assertEqual(classificar_vencimento(date(2026, 10, 16), hoje), "A VENCER")
        self.assertEqual(classificar_vencimento(date(2026, 11, 15), hoje), "A VENCER")
        self.assertEqual(classificar_vencimento(date(2026, 11, 16), hoje), "NO PRAZO")
        self.assertEqual(
            classificar_vencimento(None, hoje),
            "SEM PRÓXIMA CALIBRAÇÃO",
        )

    def test_classifica_datas_iso_persistidas_sem_inverter_mes_e_dia(self):
        hoje = date(2026, 11, 13)

        self.assertEqual(
            classificar_vencimento("2026-11-12T00:00:00", hoje),
            "VENCIDO",
        )
        self.assertEqual(classificar_vencimento("12/11/2026", hoje), "VENCIDO")

    def test_validates_required_headers_using_names(self):
        self.assertTrue(
            validar_estrutura_cal(
                [
                    "NÚMERO\nEQUIPAMENTO",
                    "EQUIPAMENTO",
                    "PRÓXIMA CALIBRAÇÃO",
                    "STATUS CALIBRAÇÃO",
                ]
            )
        )
        self.assertFalse(validar_estrutura_cal(["Nº EQUIPAMENTO", "DESCRIÇÃO"]))

    def test_loader_ignores_formulas_and_recalculates_dates_and_status(self):
        dataframe = carregar_calibracao(criar_planilha_calibracao())
        self.assertEqual(len(dataframe), 1)
        self.assertEqual(dataframe.loc[0, "Nº Equipamento"], "E-10060")
        self.assertEqual(dataframe.loc[0, "Próxima Calibração"].date(), date(2026, 1, 1))
        self.assertEqual(dataframe.loc[0, "Status Calibração"], "VENCIDO")
        self.assertEqual(dataframe.loc[0, "Fabricante"], "Não Definido")
        self.assertEqual(dataframe.loc[0, "Código Normalizado"], "E10060")

    def test_loader_errors_when_required_structure_is_missing(self):
        workbook = openpyxl.Workbook()
        worksheet = workbook.active
        worksheet.title = "CAL"
        worksheet.append(["Nº EQUIPAMENTO", "DESCRIÇÃO", "STATUS CALIBRAÇÃO"])
        worksheet.append(["A1", "Balança", "NO PRAZO"])
        buffer = BytesIO()
        workbook.save(buffer)
        with self.assertRaises(ErroEstruturaCalibracao):
            carregar_calibracao(buffer.getvalue())

    def test_exports_to_excel_and_pdf(self):
        dataframe = pd.DataFrame(
            [
                {
                    "Nº Equipamento": "E10060",
                    "Descrição": "Paquímetro",
                    "Unidade": "mm",
                    "Capacidade": "150",
                    "Local de Uso": "Laboratório",
                    "Próxima Calibração": pd.Timestamp("2026-10-01"),
                    "Status Calibração": "VENCIDO",
                    "Fabricante": "Não Definido",
                    "Setor": "Qualidade",
                    "Status Equipamento": "ATIVO",
                }
            ]
        )
        excel = exportar_excel_calibracao(dataframe)
        loaded = openpyxl.load_workbook(BytesIO(excel), data_only=True)
        self.assertEqual(loaded.active["A2"].value, "E10060")
        loaded.close()
        pdf = PdfReader(BytesIO(_pdf_calibracao(dataframe)))
        self.assertEqual(len(pdf.pages), 1)
        self.assertIn("E10060", pdf.pages[0].extract_text())

    def test_calibration_excel_export_includes_query_context(self):
        dataframe = pd.DataFrame(
            [{"Nº Equipamento": "E-1", "Código Normalizado": "E1"}]
        )

        workbook = openpyxl.load_workbook(
            BytesIO(
                exportar_excel_calibracao(
                    dataframe,
                    "Equipamentos",
                    {"Setor": "Qualidade"},
                )
            ),
            data_only=True,
        )
        self.assertEqual(workbook.sheetnames, ["Equipamentos", "Contexto"])
        contexto = {
            linha[0]: linha[1]
            for linha in workbook["Contexto"].iter_rows(
                min_row=2,
                values_only=True,
            )
        }
        self.assertEqual(contexto["Setor"], "Qualidade")
        self.assertEqual(contexto["Registros exportados"], 1)
        workbook.close()

    def test_count_chart_is_single_color_with_share_labels(self):
        dataframe = pd.DataFrame(
            {"Setor": ["Qualidade", "Manutenção", "Produção"], "Quantidade": [10, 8, 2]}
        )
        figure = figura_contagem(dataframe, "Setor", "Por setor")
        self.assertEqual(len(figure.data), 1)
        self.assertEqual(figure.data[0].marker.color, AZUL)
        self.assertEqual(list(figure.data[0].y), ["Produção", "Manutenção", "Qualidade"])
        self.assertEqual(list(figure.data[0].text), ["2 (10,0%)", "8 (40,0%)", "10 (50,0%)"])

    def test_monthly_due_chart_is_stacked_by_status_in_a_window(self):
        hoje = date(2026, 12, 18)
        dataframe = pd.DataFrame(
            [
                {"Próxima Calibração": pd.Timestamp("2026-10-01"), "Status Calibração": "VENCIDO"},
                {"Próxima Calibração": pd.Timestamp("2026-12-22"), "Status Calibração": "A VENCER"},
                {"Próxima Calibração": pd.Timestamp("2027-03-15"), "Status Calibração": "NO PRAZO"},
                {"Próxima Calibração": pd.Timestamp("2020-01-01"), "Status Calibração": "VENCIDO"},
            ]
        )
        figure, fora = figura_vencimentos(dataframe, hoje)
        self.assertEqual(fora, 1)  # 2020 fica fora da janela de 24 meses
        self.assertEqual(figure.layout.barmode, "stack")
        barras = {trace.name: trace for trace in figure.data if trace.type == "bar"}
        self.assertEqual(set(barras), {"Vencido", "A vencer", "No prazo"})
        self.assertEqual(barras["Vencido"].marker.color, CORES_STATUS_CALIBRACAO["VENCIDO"])
        self.assertEqual(sum(barras["Vencido"].y), 1)
        self.assertEqual(len(barras["Vencido"].x), MESES_PASSADOS + MESES_FUTUROS + 1)

    def test_certificate_summary_categories(self):
        self.assertEqual(categoria_certificado("Aprovado — Correção ± U"), "Aprovado")
        self.assertEqual(categoria_certificado("Reprovado — fora"), "Reprovado")
        self.assertEqual(categoria_certificado("Revisão necessária — x"), "Revisão")
        self.assertEqual(categoria_certificado("Não analisado — PDF"), "Não analisado")
        listagem = pd.DataFrame([{
            "id": 7, "Arquivo": "c.pdf", "Analisado por": "a@b.c",
            "Data/Hora": "2026-11-03 10:00:00",
            "resultado_json": '[{"Resultado": "Reprovado — x", "Certificado": "C-1", '
                              '"Identificação": "E1", "Equipamento": "Paquímetro"}]',
        }])
        resumo = resumo_certificados(listagem)
        self.assertEqual(resumo.loc[0, "Categoria"], "Reprovado")
        self.assertEqual(resumo.loc[0, "Certificado"], "C-1")
        self.assertTrue(resumo_certificados(listagem.iloc[0:0]).empty)

    def test_report_status_filters_match_calculated_status_values(self):
        dataframe = pd.DataFrame(
            {
                "Nº Equipamento": ["E1", "E2", "E3"],
                "Status Calibração": ["VENCIDO", "A VENCER", "NO PRAZO"],
            }
        )
        self.assertEqual(
            _filtrar_status_relatorio(dataframe, "Vencidos")["Nº Equipamento"].tolist(),
            ["E1"],
        )
        self.assertEqual(
            _filtrar_status_relatorio(dataframe, "A Vencer")["Nº Equipamento"].tolist(),
            ["E2"],
        )
        self.assertEqual(
            _filtrar_status_relatorio(dataframe, "No Prazo")["Nº Equipamento"].tolist(),
            ["E3"],
        )


if __name__ == "__main__":
    unittest.main()
