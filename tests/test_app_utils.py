import unittest

import pandas as pd

from core.import_validation import (
    relatorio_importacao,
    validar_colunas_obrigatorias,
    validar_duplicidade_colunas,
    validar_valores_obrigatorios,
)

from core.central_visual import ETAPAS
from core.home_navigation import (
    DESTINOS_VALIDOS,
    GRUPOS_FERRAMENTAS,
    PAINEIS,
    REDIRECIONAMENTOS,
    PAINEIS_POR_NOME,
)
from core.text_utils import chave_coluna, limpar_texto, normalizar_mes


class AppUtilityTests(unittest.TestCase):
    def test_text_helpers_preserve_existing_normalization(self):
        self.assertEqual(limpar_texto("  Calibração  "), "CALIBRACAO")
        self.assertEqual(chave_coluna(" Código-da Linha "), "CODIGO DA LINHA")
        self.assertEqual(normalizar_mes("jan"), "JANEIRO")

    def test_home_navigation_groups_keep_their_existing_destinations(self):
        self.assertEqual(
            GRUPOS_FERRAMENTAS["grupo_confiabilidade"]["paineis"],
            ("Organograma Semanal", "Gestão de CN's"),
        )
        self.assertEqual(
            GRUPOS_FERRAMENTAS["grupo_calibracao"]["paineis"],
            ("Gestão de Calibração", "Certificados de Calibração"),
        )
        self.assertEqual(set(PAINEIS_POR_NOME), {painel[0] for painel in PAINEIS})
        # Painéis substituídos saem do menu e levam a um destino que existe.
        self.assertFalse(set(REDIRECIONAMENTOS) & DESTINOS_VALIDOS)
        self.assertLessEqual(set(REDIRECIONAMENTOS.values()), DESTINOS_VALIDOS)
        self.assertLessEqual({e.destino for e in ETAPAS}, DESTINOS_VALIDOS)
        self.assertTrue(
            {"grupo_confiabilidade", "grupo_calibracao"}.issubset(DESTINOS_VALIDOS)
        )

    def test_import_validation_reports_missing_duplicate_and_empty_columns(self):
        dataframe = pd.DataFrame([["A-1", None], [None, "x"]], columns=["Status", "Status"])
        problemas = validar_duplicidade_colunas(dataframe)
        problemas += validar_colunas_obrigatorias(dataframe, ["Prazo"])
        problemas += validar_valores_obrigatorios(dataframe, ["Status"])
        relatorio = relatorio_importacao(problemas)
        self.assertEqual(len(relatorio), 3)
        self.assertIn("Cabeçalho duplicado", relatorio["Problema"].tolist())
        self.assertIn("Coluna obrigatória ausente", relatorio["Problema"].tolist())


if __name__ == "__main__":
    unittest.main()
