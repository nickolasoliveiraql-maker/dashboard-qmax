from datetime import date

import pandas as pd
import unittest

from core.quality_actions_dashboard import (
    calcular_indicadores_acoes,
    calcular_meta_esperada,
    calcular_situacao_prazo,
)


class QualityActionsDashboardTests(unittest.TestCase):
    def test_calcular_situacao_prazo_recalcula_abertas_e_preserva_concluidas(self):
        dataframe = pd.DataFrame(
            {
                "Status": ["Aberto", "Aberto", "Aberto", "Concluído"],
                "Prazo": ["2026-10-19", "2026-10-20", None, "2026-10-01"],
            }
        )

        situacoes = calcular_situacao_prazo(
            dataframe, "Status", "Prazo", date(2026, 10, 20)
        )

        self.assertEqual(
            situacoes.tolist(),
            ["Vencida", "No prazo", "Sem prazo", "Concluída"],
        )

    def test_calcular_meta_esperada_aplica_proporcao_calendario(self):
        casos = [
            ("SETEMBRO", 560.0),
            ("OUTUBRO", 560 * 20 / 31),
            ("NOVEMBRO", 0.0),
        ]
        for mes, esperada in casos:
            with self.subTest(mes=mes):
                self.assertAlmostEqual(
                    calcular_meta_esperada(560, mes, date(2026, 10, 20)),
                    esperada,
                )

    def test_calcular_indicadores_acoes_apura_kpis_e_alertas(self):
        dataframe = pd.DataFrame(
            {"Status": ["Concluído", "Aberto", "Aberto", "Outro"]}
        )
        situacoes = pd.Series(["Concluída", "Vencida", "No prazo", "Sem prazo"])

        indicadores = calcular_indicadores_acoes(
            dataframe,
            "Status",
            situacoes,
            10,
            "OUTUBRO",
            date(2026, 10, 20),
        )

        self.assertEqual(indicadores["total_realizado"], 4)
        self.assertEqual(indicadores["concluidas"], 1)
        self.assertEqual(indicadores["em_aberto"], 2)
        self.assertEqual(indicadores["vencidas"], 1)
        self.assertEqual(indicadores["no_prazo"], 1)
        self.assertAlmostEqual(indicadores["percentual_atingimento"], 0.4)
        self.assertAlmostEqual(indicadores["falta_para_meta"], 6)
        self.assertAlmostEqual(indicadores["meta_esperada"], 10 * 20 / 31)
        self.assertAlmostEqual(
            indicadores["diferenca_meta"], 4 - 10 * 20 / 31
        )


if __name__ == "__main__":
    unittest.main()
