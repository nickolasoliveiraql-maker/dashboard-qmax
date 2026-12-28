from datetime import date, datetime
from io import BytesIO
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import warnings

import openpyxl
from streamlit.testing.v1 import AppTest

from core.auth import aprovar_solicitacao, criar_usuario, provisionar_administrador
from core.msa_calculo import (
    A_VENCER,
    NO_PRAZO,
    SEM_ESTUDO,
    SITUACAO_REPROVADO,
    TENDENCIA,
    VENCIDO,
    proximo_estudo,
    situacao,
    tipo_estudo,
    validar_anos,
)
from database.audit_store import auditoria
from database.engine import (
    DATABASE_URL_SECRET,
    REQUIRE_SHARED_DATABASE_SECRET,
    engine_para_url,
    inicializar_esquema,
    obter_engine,
)
from database.msa_import import ler_matriz
from database.msa_store import (
    anular_estudo,
    atualizar_item,
    carregar_item,
    carregar_matriz,
    carregar_periodicidade,
    criar_item,
    definir_periodicidade,
    importar_matriz,
    mudar_situacao_item,
    registrar_estudo,
)

ADMIN = "admin@example.com"
QUALIDADE = "qualidade@example.com"
LEITOR = "leitor@example.com"
MOTIVO = "Ajuste combinado"
MATRIZ_REAL = Path(__file__).resolve().parents[2] / "Planilhas" / "2- SIQ MSA .xlsm"
CABECALHO = ["ASM", "RELATÓRIO", "NÚMERO EQUIPAMENTO", "EQUIPAMENTO", "ESTUDO",
             "ÚLTIMO ESTUDO", "PRÓXIMO ESTUDO", "VERIFICAÇÃO ANUAL", "SISTEMA DE MEDIÇÃO",
             "STATUS ESTUDO", "FÓRMULA", "DATA FORMATO MÊS-ANO", "EQUIPAMENTO REPORT"]
LINHAS = [  # layout da aba MSA: ASM, relatório, nº, descrição, estudo, último estudo, sistema
    (67, "042-26", "GM-GEM - 20R2", "ROB/ MESA DE TESTE", "ATRIBUTO", datetime(2026, 3, 1),
     "BODY - GM"),
    (50, 5, "E91-14", "MICROSCÓPIO", "ESTABILIDADE", datetime(2025, 7, 1), "CÉLULA SPLICE - GM"),
    (56, "007-25", "---", "VISUAL", "ATRIBUTO", datetime(2025, 8, 1), "CÉLULA SPLICE - GM"),
    (161, "001-23", "GM PKP 21M CL", "TESTE ESTANQUEIDADE", "R&R", datetime(2023, 10, 1),
     "Body PU"),
]


def matriz(linhas=LINHAS, *, aba="MSA", notas=True) -> bytes:
    livro = openpyxl.Workbook()
    folha = livro.active
    folha.title = aba
    folha["A1"], folha["C1"] = "A", "VOLTAR AO INICIO"
    folha["A2"] = "MATRIZ DE MSA"
    for coluna, titulo in enumerate(CABECALHO, start=1):
        folha.cell(3, coluna, titulo)
    for numero, (asm, rel, eq, desc, est, data, sistema) in enumerate(linhas, start=4):
        for coluna, valor in ((1, asm), (2, rel), (3, eq), (4, desc), (5, est), (6, data),
                              (8, datetime(2023, 4, 5)), (9, sistema), (10, "APROVADOS")):
            folha.cell(numero, coluna, valor)
    if notas:
        folha.cell(4 + len(linhas), 2, "Notas:\n1. A frequência ... é de 5 anos")
    saida = BytesIO()
    livro.save(saida)
    return saida.getvalue()


class RegrasTests(unittest.TestCase):
    def test_next_study_adds_365_days_per_year_like_the_sheet(self):
        # coluna G da matriz: =ÚLTIMO ESTUDO+1825 (não conta bissexto)
        self.assertEqual(proximo_estudo(date(2023, 10, 1)), date(2028, 9, 29))
        self.assertEqual(proximo_estudo(date(2026, 3, 1)), date(2031, 2, 28))
        self.assertEqual(proximo_estudo(date(2026, 3, 1), 1), date(2027, 3, 1))
        self.assertIsNone(proximo_estudo(None))

    def test_status_compares_month_and_year_like_column_k(self):
        hoje = date(2026, 12, 28)
        self.assertEqual(situacao(date(2026, 11, 30), hoje), VENCIDO)
        self.assertEqual(situacao(date(2026, 12, 1), hoje), A_VENCER)
        self.assertEqual(situacao(date(2026, 12, 31), hoje), A_VENCER)
        self.assertEqual(situacao(date(2027, 1, 1), hoje), NO_PRAZO)
        self.assertEqual(situacao(date(2025, 12, 31), hoje), VENCIDO)
        self.assertEqual(situacao(None, hoje), SEM_ESTUDO)
        self.assertEqual(situacao(date(2030, 1, 1), hoje, "REPROVADO"), SITUACAO_REPROVADO)

    def test_study_type_and_years(self):
        self.assertEqual(tipo_estudo("tendencia"), TENDENCIA)
        self.assertEqual(tipo_estudo(" r & r "), "R&R")
        self.assertEqual(tipo_estudo("Atributo"), "ATRIBUTO")
        for invalido in ("", "Calibração", None):
            with self.subTest(invalido), self.assertRaisesRegex(ValueError, "Tipo de estudo"):
                tipo_estudo(invalido)
        self.assertEqual(validar_anos(3), 3)
        for invalido in (0, 21, 2.5, "x", True):
            with self.subTest(invalido), self.assertRaises(ValueError):
                validar_anos(invalido)


class LeituraMatrizTests(unittest.TestCase):
    def test_reads_typed_columns_by_header(self):
        lidas = ler_matriz(matriz())
        self.assertEqual([l.asm for l in lidas], [67, 50, 56, 161])
        self.assertEqual(lidas[0].linha, 4)
        self.assertEqual((lidas[1].relatorio, lidas[1].tipo), ("5", "ESTABILIDADE"))
        self.assertEqual((lidas[2].equipamento, lidas[2].descricao), ("", "VISUAL"))
        self.assertEqual(lidas[3].sistema, "BODY PU")
        self.assertEqual(lidas[0].data, date(2026, 3, 1))

    def test_finds_msa_sheet_among_others(self):
        livro = openpyxl.load_workbook(BytesIO(matriz()))
        livro.create_sheet("INICIO", 0)["A1"] = "ANÁLISE DO SISTEMA DE MEDIÇÃO"
        saida = BytesIO()
        livro.save(saida)
        self.assertEqual(len(ler_matriz(saida.getvalue())), 4)

    def test_rejects_invalid_rows(self):
        base = list(LINHAS[0])
        casos = {
            "já apareceu": [LINHAS[0], LINHAS[0]],
            "Tipo de estudo": [(*base[:4], "CALIBRAÇÃO", *base[5:])],
            "não é uma data": [(*base[:5], "mar/26", base[6])],
            "SISTEMA DE MEDIÇÃO": [(*base[:6], "")],
            "inteiro positivo": [(-3, *base[1:])],
        }
        for trecho, linhas in casos.items():
            with self.subTest(trecho), self.assertRaisesRegex(ValueError, trecho):
                ler_matriz(matriz(linhas))
        for trecho, conteudo in {"vazio": b"", "Excel": b"nao e planilha",
                                 "Não achei": _planilha_sem_matriz()}.items():
            with self.subTest(trecho), self.assertRaisesRegex(ValueError, trecho):
                ler_matriz(conteudo)

    @unittest.skipUnless(MATRIZ_REAL.exists(), "planilha real fora do repositório")
    def test_real_matrix_matches_next_study_column(self):
        lidas = ler_matriz(MATRIZ_REAL.read_bytes())
        self.assertEqual(len(lidas), 118)
        tipos = {}
        for linha in lidas:
            tipos[linha.tipo] = tipos.get(linha.tipo, 0) + 1
        self.assertEqual(tipos, {"ATRIBUTO": 57, "ESTABILIDADE": 22, "LINEARIDADE": 20, "R&R": 19})
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            folha = openpyxl.load_workbook(MATRIZ_REAL, data_only=True, read_only=True)["MSA"]
            proximos = {r[0]: r[6].date() for r in folha.iter_rows(min_row=4, values_only=True)
                        if isinstance(r[0], int)}
        for linha in lidas:  # a coluna G (fórmula) gravada pelo Excel
            self.assertEqual(proximo_estudo(linha.data), proximos[linha.asm], linha.asm)


def _planilha_sem_matriz() -> bytes:
    livro = openpyxl.Workbook()
    livro.active["A1"] = "nada aqui"
    saida = BytesIO()
    livro.save(saida)
    return saida.getvalue()


def _tela(email, perfil):
    from core.msa import tela_msa

    tela_msa({"email": email, "perfil": perfil, "nome": "Teste"})


class MatrizStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.database_url = "sqlite:///" + (Path(self.temp_dir.name) / "msa.db").as_posix()
        self.env_patch = patch.dict(os.environ, {
            DATABASE_URL_SECRET: self.database_url, REQUIRE_SHARED_DATABASE_SECRET: "false"})
        self.env_patch.start()
        inicializar_esquema()
        provisionar_administrador("Admin", ADMIN, "SenhaSegura!123")
        for nome, email, perfil in (("Qualidade", QUALIDADE, "QUALIDADE"),
                                    ("Leitor", LEITOR, "LEITOR")):
            aprovar_solicitacao(criar_usuario(nome, email, "SenhaSegura!456"), ADMIN, perfil)

    def tearDown(self):
        self.env_patch.stop()
        engine_para_url(self.database_url).dispose()
        engine_para_url.cache_clear()
        self.temp_dir.cleanup()

    def linha(self, asm, hoje=date(2026, 12, 28)):
        tabela = carregar_matriz(LEITOR, hoje=hoje)
        return tabela[tabela["ASM"] == asm].iloc[0]

    def test_import_creates_items_and_recomputes_schedule(self):
        resultado = importar_matriz(matriz(), "2- SIQ MSA .xlsm", QUALIDADE)
        self.assertEqual(resultado, {"novos": 4, "atualizados": 0, "inalterados": 0,
                                     "estudos": 4})
        tabela = carregar_matriz(LEITOR, hoje=date(2026, 12, 28))
        self.assertEqual(list(tabela["ASM"]), [50, 56, 67, 161])
        visual = self.linha(56)
        self.assertEqual((visual["Equipamento"], visual["Relatório"]), ("", "007-25"))
        self.assertEqual(visual["Próximo estudo"], date(2030, 7, 31))
        self.assertEqual(visual["Situação"], NO_PRAZO)
        self.assertEqual(self.linha(161)["Próximo estudo"], date(2028, 9, 29))
        self.assertEqual(self.linha(67, hoje=date(2031, 2, 3))["Situação"], A_VENCER)
        self.assertEqual(self.linha(67, hoje=date(2031, 3, 1))["Situação"], VENCIDO)
        self.assertEqual(self.linha(50)["Resultado"], "Aprovado")

    def test_reimport_is_idempotent_and_records_changes(self):
        importar_matriz(matriz(), "m.xlsm", QUALIDADE)
        self.assertEqual(importar_matriz(matriz(), "m.xlsm", QUALIDADE)["inalterados"], 4)
        novas = list(LINHAS)
        novas[1] = (50, "011-26", "E91-14", "MICROSCÓPIO", "ESTABILIDADE",
                    datetime(2026, 10, 1), "CÉLULA SPLICE - VW")
        resultado = importar_matriz(matriz(novas), "m2.xlsm", QUALIDADE)
        self.assertEqual((resultado["atualizados"], resultado["estudos"]), (1, 1))
        linha = self.linha(50)
        self.assertEqual((linha["Relatório"], linha["Último estudo"]), ("011-26", date(2026, 10, 1)))
        self.assertEqual(linha["Sistema de medição"], "CÉLULA SPLICE - VW")
        item = carregar_item(int(linha["id"]), LEITOR)
        self.assertEqual([e["relatorio"] for e in item["estudos"]], ["011-26", "5"])
        with obter_engine().connect() as conexao:
            campos = {r.campo for r in conexao.execute(
                auditoria.select().where(auditoria.c.entidade_id == "ASM-50"))}
        self.assertTrue({"Sistema de medição", "Estudo"} <= campos)

    def test_permissions(self):
        with self.assertRaises(PermissionError):
            importar_matriz(matriz(), "m.xlsm", LEITOR)
        with self.assertRaises(PermissionError):
            criar_item({"tipo": "R&R", "descricao": "PAQUÍMETRO", "sistema": "IP - GM"}, LEITOR)
        importar_matriz(matriz(), "m.xlsm", ADMIN)
        with self.assertRaises(PermissionError):
            definir_periodicidade("ATRIBUTO", 3, LEITOR, motivo=MOTIVO)
        self.assertEqual(len(carregar_matriz(LEITOR)), 4)

    def test_periodicity_per_type_moves_due_date(self):
        importar_matriz(matriz(), "m.xlsm", QUALIDADE)
        self.assertEqual(carregar_periodicidade(LEITOR)["ATRIBUTO"], 5)
        with self.assertRaisesRegex(ValueError, "Motivo|motivo"):
            definir_periodicidade("ATRIBUTO", 3, QUALIDADE, motivo="")
        self.assertTrue(definir_periodicidade("Atributo", 3, QUALIDADE, motivo=MOTIVO))
        self.assertFalse(definir_periodicidade("ATRIBUTO", 3, QUALIDADE, motivo=MOTIVO))
        self.assertEqual(self.linha(67)["Próximo estudo"], date(2029, 2, 28))  # +1095 dias
        self.assertEqual(self.linha(50)["Próximo estudo"], date(2030, 6, 30))  # outro tipo

    def test_external_study_rejected_study_and_annulment(self):
        importar_matriz(matriz(), "m.xlsm", QUALIDADE)
        item_id = int(self.linha(161)["id"])
        with self.assertRaisesRegex(ValueError, "relatório"):
            registrar_estudo(item_id, {"data": date(2026, 11, 5), "resultado": "APROVADO"},
                             QUALIDADE)
        with self.assertRaisesRegex(ValueError, "futura"):
            registrar_estudo(item_id, {"data": date(2999, 1, 1), "relatorio": "x",
                                       "resultado": "APROVADO"}, QUALIDADE)
        registrar_estudo(item_id, {"data": date(2026, 11, 5), "relatorio": "015-26",
                                   "resultado": "REPROVADO"}, QUALIDADE)
        linha = self.linha(161)
        self.assertEqual((linha["Relatório"], linha["Situação"]), ("015-26", SITUACAO_REPROVADO))
        estudo = carregar_item(item_id, LEITOR)["estudos"][0]
        with self.assertRaises(ValueError):
            anular_estudo(estudo["id"], QUALIDADE, motivo="")
        anular_estudo(estudo["id"], QUALIDADE, motivo=MOTIVO)
        linha = self.linha(161)
        self.assertEqual((linha["Relatório"], linha["Situação"]), ("001-23", NO_PRAZO))
        self.assertEqual(len(carregar_item(item_id, LEITOR)["estudos"]), 2)  # anulado fica

    def test_new_item_takes_next_asm_and_can_be_corrected_and_inactivated(self):
        importar_matriz(matriz(), "m.xlsm", QUALIDADE)
        asm = criar_item({"tipo": "Linearidade", "equipamento": " E2200-14 ",
                          "descricao": "micrômetro", "sistema": "inspeção de recebimento"},
                         QUALIDADE)
        self.assertEqual(asm, 162)
        linha = self.linha(162)
        self.assertEqual((linha["Equipamento"], linha["Descrição"], linha["Situação"]),
                         ("E2200-14", "MICRÔMETRO", SEM_ESTUDO))
        item_id = int(linha["id"])
        with self.assertRaises(ValueError):
            atualizar_item(item_id, {"sistema": "IP - GM"}, QUALIDADE, motivo="")
        self.assertEqual(atualizar_item(item_id, {"sistema": "IP - GM"}, QUALIDADE,
                                        motivo=MOTIVO), 1)
        mudar_situacao_item(item_id, False, QUALIDADE, motivo=MOTIVO)
        self.assertFalse(self.linha(162)["Ativo"])
        with self.assertRaisesRegex(ValueError, "inativo"):
            registrar_estudo(item_id, {"data": date(2026, 1, 1), "relatorio": "1",
                                       "resultado": "APROVADO"}, QUALIDADE)
        with self.assertRaisesRegex(ValueError, "já está"):
            mudar_situacao_item(item_id, False, QUALIDADE, motivo=MOTIVO)

    def test_flags_equipment_in_calibration_register(self):
        from database.calibration_store import importar_equipamentos
        from tests.test_calibration_store import dataframe_equipamentos

        importar_matriz(matriz(), "m.xlsm", QUALIDADE)
        self.assertFalse(self.linha(50)["Na calibração"])
        equipamento = dataframe_equipamentos()
        equipamento["Nº Equipamento"], equipamento["Código Normalizado"] = "E 91-14", "E9114"
        importar_equipamentos(equipamento, ADMIN)
        self.assertTrue(self.linha(50)["Na calibração"])
        self.assertFalse(self.linha(56)["Na calibração"])  # visual, sem nº

    def test_screens_render_for_management_and_reader(self):
        app = AppTest.from_function(_tela, args=(ADMIN, "ADMIN"), default_timeout=60)
        app.run()
        self.assertFalse(app.exception, app.exception)
        self.assertIn("vazia", app.info[0].value)
        importar_matriz(matriz(), "m.xlsm", QUALIDADE)
        from core.msa import ABA_IMPORTAR, ABA_MATRIZ, ABA_PERIODICIDADE, _matriz_em_cache

        _matriz_em_cache.clear()
        for aba in (ABA_MATRIZ, ABA_PERIODICIDADE, ABA_IMPORTAR):
            app.session_state["qmax_abas_cal_msa"] = aba
            app.run()
            self.assertFalse(app.exception, f"{aba}: {app.exception}")
        app.session_state["qmax_abas_cal_msa"] = ABA_MATRIZ
        app.run()
        self.assertIn("Estudos na matriz", " ".join(m.value for m in app.markdown))
        self.assertEqual(len(app.dataframe[0].value), 4)
        app.selectbox(key="msa_item").select(int(self.linha(50)["id"])).run()
        self.assertFalse(app.exception, app.exception)
        self.assertIn("ASM 50", " ".join(m.value for m in app.markdown))
        leitor = AppTest.from_function(_tela, args=(LEITOR, "LEITOR"), default_timeout=60)
        leitor.session_state["qmax_abas_cal_msa"] = ABA_IMPORTAR
        leitor.run()
        self.assertFalse(leitor.exception, leitor.exception)
        self.assertNotEqual(leitor.session_state["qmax_abas_cal_msa"], ABA_IMPORTAR)
        self.assertFalse(any("Novo item" in e.label for e in leitor.expander))


if __name__ == "__main__":
    unittest.main()
