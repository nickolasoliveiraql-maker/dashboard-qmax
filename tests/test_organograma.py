from io import BytesIO
import unittest
from unittest.mock import patch

import openpyxl
from streamlit.testing.v1 import AppTest

from core.cn_management import SECAO_ORGANOGRAMA, secoes_cns
from core.pdf_batch import ArquivoCertificado as Arquivo


def _tela():
    from core.organograma import render_organograma

    render_organograma()


class OrganogramaTests(unittest.TestCase):
    def test_tab_only_for_profiles_that_can_upload(self):
        for perfil in ("ADMIN", "QUALIDADE"):
            self.assertIn(SECAO_ORGANOGRAMA, secoes_cns({"perfil": perfil}))
        self.assertNotIn(SECAO_ORGANOGRAMA, secoes_cns({"perfil": "LEITOR"}))

    def test_screen_handles_missing_and_incompatible_files(self):
        app = AppTest.from_function(_tela, default_timeout=30)
        app.run()
        self.assertFalse(app.exception, app.exception)
        self.assertIn("não fica guardada", app.caption[0].value)
        saida = BytesIO()
        livro = openpyxl.Workbook()
        livro.active.append(["Coluna qualquer"])
        livro.save(saida)
        for nome, conteudo in (("semana.xlsx", saida.getvalue()), ("ruim.xlsx", b"nao e excel")):
            with self.subTest(nome=nome), patch(
                "core.organograma.st.file_uploader", return_value=Arquivo(nome, conteudo)
            ):
                app.run()
                self.assertFalse(app.exception, app.exception)
                self.assertTrue(app.error)


if __name__ == "__main__":
    unittest.main()
