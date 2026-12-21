from datetime import date, datetime
from io import BytesIO
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import openpyxl

from core.auth import aprovar_solicitacao, criar_usuario, provisionar_administrador
from database.engine import (
    DATABASE_URL_SECRET,
    REQUIRE_SHARED_DATABASE_SECRET,
    engine_para_url,
    inicializar_esquema,
)
from database.organograma_import import (
    executar_importacao,
    planejar_importacao,
    resolver_siglas,
)
from database.organograma_store import adicionar_pessoa, carregar_semana, definir_semana

ADMIN = "admin@example.com"
QUALIDADE = "qualidade@example.com"
LEITOR = "leitor@example.com"


def planilha(segunda, terca=(), *, semana=51, justificativa=None) -> bytes:
    """Modelo real: A7:B7 mesclada (número + atividade) e blocos de 3 colunas."""
    livro = openpyxl.Workbook()
    aba = livro.active
    aba["A1"] = "ORGANOGRAMA SEMANAL DE ATIVIDADES"
    for linha, (rotulo, valor) in enumerate((
        ("RESPONSÁVEL:", "SUZANA HORA"), ("SETOR / ÁREA:", "QUALIDADE FLUXO 4"),
        ("SEMANA (DATA):", semana), ("OBJETIVO / PRIORIDADE DA SEMANA:", "Liberação MY27.5"),
    ), 2):
        aba.cell(linha, 4, rotulo)
        aba.cell(linha, 9, valor)
    aba["A7"] = "ATIVIDADE"
    aba["C7"], aba["D7"] = "HORAS", "N/G"
    for coluna in (5, 8, 11, 14):
        for i, titulo in enumerate(("ATIVIDADE", "HORAS", "N/G")):
            aba.cell(7, coluna + i, titulo)
    for i in range(10):
        aba.cell(8 + i, 1, i + 1)
    for coluna, itens in ((2, segunda), (5, terca)):
        for i, item in enumerate(itens):
            for j, valor in enumerate(item):
                aba.cell(8 + i, coluna + j, valor)
    aba["A18"] = "TOTAL SEMANAL"
    aba["A19"], aba["C19"] = "Horas previstas WK", 30.3
    aba["A22"], aba["C22"] = "DIA / N-G", "ATIVIDADE AFETADA"
    if justificativa:
        aba["A23"], aba["C23"] = justificativa
    aba["A31"] = "RESPONSÁVEL PELA ATIVIDADE"
    saida = BytesIO()
    livro.save(saida)
    return saida.getvalue()


class SiglasTests(unittest.TestCase):
    def test_resolution(self):
        equipe = {"N": 1, "G": 2, "NICKOLAS": 1, "NA": 3}
        for texto, esperado in (
            ("N", [1]), ("ng", [1, 2]), ("N/G", [1, 2]), ("N e G", [1, 2]), ("Nickolas", [1]),
            ("NA", [3]), ("NX", []), ("X", []), ("", []),
        ):
            with self.subTest(texto=texto):
                self.assertEqual(resolver_siglas(texto, equipe), esperado)


class ImportacaoTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.database_url = "sqlite:///" + (Path(self.temp_dir.name) / "imp.db").as_posix()
        self.env_patch = patch.dict(
            os.environ,
            {DATABASE_URL_SECRET: self.database_url, REQUIRE_SHARED_DATABASE_SECRET: "false"},
        )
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

    def _equipe(self):
        self.n = adicionar_pessoa("N", "Nickolas", QUALIDADE)
        self.g = adicionar_pessoa("G", "Giovana", QUALIDADE)

    def test_plan_and_import_week(self):
        self._equipe()
        definir_semana(2026, 51, QUALIDADE, area="Área já definida")
        plano = planejar_importacao(
            planilha([("Dimensional", 3, "NG"), ("Postagem", 6, "N")], [("Mesas", 1.3, "G")]),
            "semana.xlsx", QUALIDADE)
        self.assertEqual((plano.semana, plano.responsavel, plano.pendencias),
                         (51, "SUZANA HORA", []))
        self.assertEqual(plano.tabela()["Horas"].tolist(), ["3", "6", "1,3"])
        self.assertEqual(carregar_semana(LEITOR, 2026, 51)["atividades"], [])  # só pré-visualiza
        self.assertEqual(executar_importacao(plano, 2026, 51, QUALIDADE), 3)
        semana = carregar_semana(LEITOR, 2026, 51)
        self.assertEqual(semana["carga"].groupby("sigla")["horas"].sum().to_dict(),
                         {"N": 9.0, "G": 4.3})
        self.assertEqual((semana["area"], semana["objetivo"]),
                         ("Área já definida", "Liberação MY27.5"))
        with self.assertRaisesRegex(ValueError, "já tem atividades"):
            executar_importacao(plano, 2026, 51, QUALIDADE)

    def test_problem_rows_become_pending_items(self):
        self._equipe()
        plano = planejar_importacao(planilha([
            ("Boa", 1, "N"), ("Sem horas", None, "N"), ("Outra pessoa", 2, "X"),
            (None, 2, "N"), ("Hora ruim", "duas", "G"), ("Sem dono", 1, None),
        ], justificativa=("SEG / N", "Dimensional")), "s.xlsx", QUALIDADE)
        self.assertEqual([a["descricao"] for a in plano.atividades], ["Boa"])
        problemas = plano.tabela_pendencias()["Problema"].tolist()
        self.assertEqual(len(problemas), 6)
        for texto, problema in zip(
            ("sem horas", "“X” não está", "Atividade", "Horas", "“” não está", "aba Realizado"),
            problemas,
        ):
            self.assertIn(texto, problema)

    def test_week_from_date_and_missing(self):
        self._equipe()
        for valor, esperado in ((datetime(2026, 12, 14), (2026, 51)), ("WK07", (None, 7)),
                                (None, (None, None)), (99, (None, None))):
            with self.subTest(valor=valor):
                plano = planejar_importacao(
                    planilha([("A", 1, "N")], semana=valor), "s.xlsx", QUALIDADE)
                self.assertEqual((plano.ano, plano.semana), esperado)

    def test_rejections(self):
        conteudo = planilha([("A", 1, "N")])
        with self.assertRaisesRegex(ValueError, "Cadastre a equipe"):
            planejar_importacao(conteudo, "s.xlsx", QUALIDADE)
        self._equipe()
        with self.assertRaises(PermissionError):
            planejar_importacao(conteudo, "s.xlsx", LEITOR)
        with self.assertRaisesRegex(ValueError, ".xlsx ou .xlsm"):
            planejar_importacao(conteudo, "s.xlsb", QUALIDADE)
        saida = BytesIO()
        openpyxl.Workbook().save(saida)
        with self.assertRaisesRegex(ValueError, "cabeçalho"):
            planejar_importacao(saida.getvalue(), "s.xlsx", QUALIDADE)
        vazio = planejar_importacao(planilha([]), "s.xlsx", QUALIDADE)
        with self.assertRaisesRegex(ValueError, "não tem atividades"):
            executar_importacao(vazio, date.today().year, 1, QUALIDADE)


if __name__ == "__main__":
    unittest.main()
