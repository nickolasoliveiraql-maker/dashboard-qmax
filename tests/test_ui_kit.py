import unittest

from core.login_visual import FOTOS, PASTA_FOTOS, vitrine_html
from core.ui_kit import cartoes_html, css_entrada_painel


class UiKitTests(unittest.TestCase):
    def test_panel_entrance_differs_per_panel(self):
        ftq, cns = css_entrada_painel("FTQ"), css_entrada_painel("Gestão de CN's")
        self.assertIn("qmax_painel_ftq", ftq)
        self.assertNotEqual(ftq, cns)
        self.assertIn("prefers-reduced-motion", ftq)

    def test_kpi_cards(self):
        html = cartoes_html([
            {"icone": "🐞", "rotulo": "Defeitos", "valor": 1905},
            {"icone": "🧹", "rotulo": "Saneados", "valor": "68%", "progresso": 0.68, "tom": "bom"},
            {"icone": "x", "rotulo": "<b>", "valor": "<script>", "tom": "inválido"},
        ])
        self.assertIn("--qmax-alvo:1905", html)  # inteiro conta até o valor
        self.assertIn("aria-label='1905'", html)
        self.assertIn("qmax-kpi bom", html)
        self.assertIn("&lt;script&gt;", html)
        self.assertNotIn("inválido", html)
        self.assertIn("--qmax-colunas:3", html)

    def test_login_showcase_has_all_photos(self):
        for arquivo, _ in FOTOS:
            self.assertTrue((PASTA_FOTOS / arquivo).exists(), arquivo)
        html = vitrine_html()
        self.assertEqual(html.count("class='qmax-slide'"), len(FOTOS))
        self.assertIn("--qmax-ciclo:24s", html)
        self.assertIn("animation-delay:18s", html)


if __name__ == "__main__":
    unittest.main()
