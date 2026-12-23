from datetime import datetime
import unittest

from streamlit.testing.v1 import AppTest

from core.central_visual import ETAPAS, Indicador, banner_html, cartao_html, no_html, saudacao
from core.login_visual import FOTOS, PASTA_FOTOS, marca_login, vitrine_html
from core.marca import css_logo_cabecalho, logo_data_uri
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

    def test_line_icons_replace_emojis(self):
        import pandas as pd

        from core.ui_kit import colorir, rotulo_material

        self.assertEqual(rotulo_material("📊 Painel"), ":material/bar_chart: Painel")
        self.assertEqual(rotulo_material("⬇️ Exportar"), ":material/download: Exportar")
        self.assertEqual(rotulo_material("Sem emoji"), "Sem emoji")
        self.assertEqual(rotulo_material("🦄 Desconhecido"), "🦄 Desconhecido")
        html = cartoes_html([{"icone": ":material/timer:", "rotulo": "T", "valor": 1},
                             {"icone": "🧹", "rotulo": "S", "valor": 2}])
        self.assertIn("<span class='qmax-ico' aria-hidden='true'>timer</span>", html)
        self.assertIn("cleaning_services</span>", html)  # emoji mapeado vira ícone
        self.assertIn("color:#ff6b6e", cartoes_html([{"icone": "🔴", "rotulo": "V", "valor": 1}]))
        self.assertIn("🦄", cartoes_html([{"icone": "🦄", "rotulo": "U", "valor": 1}]))
        from core.ui_kit import sem_emoji
        self.assertEqual(sem_emoji("🗂️ Cadastros CN"), "Cadastros CN")
        self.assertEqual(sem_emoji("Sem emoji"), "Sem emoji")
        tabela = pd.DataFrame({"Nível": ["Crítico", "Outro"], "X": ["a b", "c aberta"]})
        estilos = colorir(tabela, {"Nível": {"Crítico": "#f00"},
                                   "X": lambda v: "#0f0" if v.endswith("aberta") else None,
                                   "Inexistente": {}})._compute().ctx
        self.assertEqual(estilos[(0, 0)], [("color", "#f00"), ("font-weight", "600")])
        self.assertNotIn((1, 0), estilos)
        self.assertEqual(estilos[(1, 1)][0], ("color", "#0f0"))

    def test_login_showcase_has_all_photos(self):
        for arquivo, _ in FOTOS:
            self.assertTrue((PASTA_FOTOS / arquivo).exists(), arquivo)
        html = vitrine_html()
        self.assertEqual(html.count("class='qmax-slide'"), len(FOTOS))
        self.assertIn("--qmax-ciclo:24s", html)
        self.assertIn("animation-delay:18s", html)
        # o zoom fica na foto; a etiqueta do carro fica fora dela (não é cortada)
        self.assertEqual(html.count("class='qmax-foto'"), len(FOTOS))
        self.assertIn("</div><span class='qmax-carro'>", html)

    def test_brand_logo(self):
        self.assertTrue(logo_data_uri().startswith("data:image/svg+xml;base64,"))
        self.assertIn("alt='Versigent'", marca_login())
        self.assertIn(".header-blue::after", css_logo_cabecalho())


class CentralTests(unittest.TestCase):
    def test_greeting_by_time_of_day(self):
        self.assertEqual(saudacao(datetime(2026, 12, 18, 8)), "Bom dia")
        self.assertEqual(saudacao(datetime(2026, 12, 18, 14)), "Boa tarde")
        self.assertEqual(saudacao(datetime(2026, 12, 18, 22)), "Boa noite")
        self.assertEqual(saudacao(datetime(2026, 12, 18, 3)), "Boa noite")

    def test_banner_lists_only_lit_alerts(self):
        indicadores = {
            "Gestão de CN's": Indicador(43, "CNs ativas", 18, "CNs atrasadas"),
            "Gestão de Calibração": Indicador(586, "equipamentos", 0, "calibrações vencidas"),
            "FTQ": Indicador(None, "indicador indisponível"),
        }
        html = banner_html("maria <b>silva</b>", datetime(2026, 12, 18, 9), indicadores)
        self.assertIn("Bom dia, Maria.", html)
        self.assertIn("warning</span> 18 CNs atrasadas", html)
        self.assertNotIn("calibrações vencidas", html)
        self.assertNotIn("<b>", html)
        tudo_ok = banner_html(None, datetime(2026, 12, 18, 15), {})
        self.assertIn("Boa tarde.", tudo_ok)
        self.assertIn("Nenhuma pendência crítica", tudo_ok)

    def test_cards_and_nodes(self):
        etapa = ETAPAS[1]
        html = cartao_html(etapa, Indicador(43, "CNs ativas", 18, "CNs atrasadas"))
        self.assertIn("02 · Tratar", html)
        self.assertIn("--qmax-alvo:43", html)
        self.assertIn("warning</span> 18 CNs atrasadas", html)
        self.assertIn("qmax-etapa-alerta ok", cartao_html(etapa, Indicador(5, "x", 0, "y")))
        self.assertIn("—", cartao_html(etapa, Indicador(None, "indisponível")))
        self.assertNotIn("qmax-kpi-valor", cartao_html(ETAPAS[4], None))
        self.assertIn("qmax-no acima primeiro",
                      no_html(ETAPAS[0], acima=True, primeiro=True, ultimo=False))
        self.assertEqual([e.verbo for e in ETAPAS],
                         ["Detectar", "Tratar", "Agir", "Medir", "Custear"])

    def test_central_screen_navigates(self):
        def tela():
            from datetime import datetime

            import streamlit as st

            from core.central_visual import Indicador, render_central

            def navegar(destino):
                st.session_state["destino"] = destino

            render_central({"nome": "Ana"}, {"FTQ": Indicador(10, "defeitos", 2, "pendentes")},
                           navegar, agora=datetime(2026, 12, 18, 10), pode_administrar=False)

        app = AppTest.from_function(tela, default_timeout=30)
        app.run()
        self.assertFalse(app.exception, app.exception)
        rotulos = [b.key for b in app.button]
        self.assertEqual(len([k for k in rotulos if k.startswith("qmax_ir_base_")]), 1)
        app.button(key="qmax_ir_3").click().run()
        self.assertEqual(app.session_state["destino"], "Cartões Q-MAX")


if __name__ == "__main__":
    unittest.main()
