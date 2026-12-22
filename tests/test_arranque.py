from datetime import date
from decimal import Decimal
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

from core.auth import aprovar_solicitacao, criar_usuario, provisionar_administrador
from database.arranque_store import (
    atualizar_projeto,
    carregar_arranque,
    criar_projeto,
    mudar_situacao,
    normalizar_pn,
    tabela_curva,
    teorica_de,
)
from database.audit_store import auditoria
from database.engine import (
    DATABASE_URL_SECRET,
    REQUIRE_SHARED_DATABASE_SECRET,
    engine_para_url,
    inicializar_esquema,
    obter_engine,
)

ADMIN = "admin@example.com"
QUALIDADE = "qualidade@example.com"
LEITOR = "leitor@example.com"
MOTIVO = "Ajuste combinado"
EXEMPLO = {  # exemplo do documento EAEW_0-3_CS_POR_00-51, com o fator D
    "nome": "Body 01 MY27.5", "data_inicio": date(2027, 1, 4), "ftq_semelhante": "50000",
    "cond_a": "A.2", "cond_b": "B.3", "cond_c": "C.1", "cond_d": "D.3", "dias": 40,
    "pns": ["84 123 456", "84123457"],
}


def _tela(email, perfil):
    from core.arranque import tela_curva_arranque

    tela_curva_arranque({"email": email, "perfil": perfil, "nome": "Teste"})


class ArranqueTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.database_url = "sqlite:///" + (Path(self.temp_dir.name) / "arr.db").as_posix()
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

    def projeto(self, nome=EXEMPLO["nome"]):
        return next(p for p in carregar_arranque(LEITOR) if p["nome"] == nome)

    def test_create_stores_exact_inputs_and_recomputes_curve(self):
        criar_projeto({**EXEMPLO, "ftq_semelhante": 50000.0}, QUALIDADE)
        projeto = self.projeto()
        self.assertEqual(projeto["ftq_semelhante"], "50000")
        self.assertEqual(projeto["pns"], ["84123456", "84123457"])
        self.assertEqual(projeto["melhoria_manual"], "")
        teorica = teorica_de(projeto)
        self.assertEqual((teorica.inicial, teorica.final), (Decimal(360000), Decimal(32500)))
        tabela = tabela_curva(teorica)
        self.assertEqual(len(tabela), 40)
        self.assertEqual(tabela["Meta"].iloc[1], Decimal(343625))

    def test_manual_improvement_is_exact(self):
        criar_projeto({**EXEMPLO, "melhoria_manual": "0.125", "dias": 25}, QUALIDADE)
        teorica = teorica_de(self.projeto())
        self.assertEqual(self.projeto()["melhoria_manual"], "0.125")
        self.assertEqual((teorica.curva, teorica.final), (4, Decimal(43750)))
        self.assertTrue(teorica.melhoria_manual)

    def test_validation(self):
        casos = {
            "PN": {"pns": [" ", ""]},
            "nome": {"nome": "ab"},
            "dias": {"dias": 22},
            "maior que zero": {"ftq_semelhante": "0"},
            "desconhecida": {"cond_b": "B.9"},
            "condição D": {"cond_d": ""},
            "melhoria": {"melhoria_manual": "1"},
            "data": {"data_inicio": None},
        }
        for trecho, alteracao in casos.items():
            with self.subTest(trecho), self.assertRaisesRegex(ValueError, trecho):
                criar_projeto({**EXEMPLO, **alteracao}, QUALIDADE)
        criar_projeto(EXEMPLO, QUALIDADE)
        with self.assertRaisesRegex(ValueError, "Já existe"):
            criar_projeto({**EXEMPLO, "nome": "body 01 my27.5"}, QUALIDADE)
        with self.assertRaises(PermissionError):
            criar_projeto({**EXEMPLO, "nome": "Outro"}, LEITOR)
        self.assertEqual(normalizar_pn(" 84 12\t3 "), "84123")

    def test_edit_pns_and_situation_with_audit(self):
        projeto_id = criar_projeto(EXEMPLO, QUALIDADE)
        with self.assertRaisesRegex(ValueError, "motivo"):
            atualizar_projeto(projeto_id, {"dias": 30}, QUALIDADE, motivo="")
        mudou = atualizar_projeto(projeto_id, {"dias": 30, "pns": ["84123456", "99"]},
                                  QUALIDADE, motivo=MOTIVO)
        self.assertEqual(mudou, 2)
        projeto = self.projeto()
        self.assertEqual((projeto["dias"], projeto["pns"]), (30, ["84123456", "99"]))
        self.assertEqual(teorica_de(projeto).curva, 3)
        # PN que saiu e voltou reaproveita a linha (sem duplicar)
        atualizar_projeto(projeto_id, {"pns": ["84123457", "84123456"]}, QUALIDADE, motivo=MOTIVO)
        self.assertEqual(self.projeto()["pns"], ["84123456", "84123457"])
        self.assertEqual(atualizar_projeto(projeto_id, dict(EXEMPLO, dias=30), QUALIDADE,
                                           motivo=MOTIVO), 0)
        mudar_situacao(projeto_id, False, QUALIDADE, motivo="Arranque finalizado")
        with self.assertRaisesRegex(ValueError, "encerrado"):
            atualizar_projeto(projeto_id, {"dias": 40}, QUALIDADE, motivo=MOTIVO)
        mudar_situacao(projeto_id, True, QUALIDADE, motivo="Reaberto por engano")
        with self.assertRaises(PermissionError):
            mudar_situacao(projeto_id, False, LEITOR, motivo=MOTIVO)
        with obter_engine().connect() as conexao:
            tipos = [linha.tipo_alteracao for linha in conexao.execute(
                auditoria.select().where(auditoria.c.entidade_id == f"ARR-{projeto_id}"))]
        self.assertEqual(set(tipos), {"CRIAÇÃO", "EDIÇÃO", "ENCERRAMENTO", "REABERTURA"})

    def _app(self, email=QUALIDADE, perfil="QUALIDADE"):
        app = AppTest.from_function(_tela, args=(email, perfil), default_timeout=30)
        app.run()
        self.assertFalse(app.exception, app.exception)
        return app

    def test_screen_create_and_show_curve(self):
        app = self._app()
        self.assertIn("Cadastre o primeiro", app.info[0].value)
        botao = app.button(key="arr_novo_btn")
        self.assertTrue(botao.disabled)
        app.text_input(key="arr_novo_0_nome").set_value("Body 02")
        app.multiselect(key="arr_novo_0_pns").set_value(["84123456"])
        app.number_input(key="arr_novo_0_ftq").set_value(50000.0)
        for campo, valor in (("cond_a", "A.2"), ("cond_b", "B.3"), ("cond_c", "C.1"),
                             ("cond_d", "D.3")):
            app.selectbox(key=f"arr_novo_0_{campo}").set_value(valor)
        app.run()
        self.assertIn("360.000 PPM", " ".join(c.value for c in app.caption))
        app.button(key="arr_novo_btn").click().run()
        self.assertFalse(app.exception, app.exception)
        self.assertIn("Body 02 cadastrado", app.success[0].value)
        textos = " ".join(m.value for m in app.markdown)
        self.assertIn("360.000 PPM", textos)
        self.assertIn("32.500 PPM", textos)
        self.assertEqual(teorica_de(self.projeto("Body 02")).inicial, Decimal(360000))

    def test_manual_improvement_on_screen(self):
        criar_projeto(EXEMPLO, QUALIDADE)
        app = self._app()
        projeto_id = self.projeto()["id"]
        app.toggle(key=f"arr_ed_{projeto_id}_0_auto").set_value(False).run()
        app.number_input(key=f"arr_ed_{projeto_id}_0_manual").set_value(50.0)
        app.text_input(key=f"arr_ed_mot_{projeto_id}_0").set_value(MOTIVO).run()
        app.button(key=f"arr_ed_btn_{projeto_id}").click().run()
        self.assertFalse(app.exception, app.exception)
        self.assertEqual(self.projeto()["melhoria_manual"], "0.5")
        self.assertIn("25.000 PPM", " ".join(m.value for m in app.markdown))

    def test_reader_sees_curve_without_management(self):
        criar_projeto(EXEMPLO, QUALIDADE)
        app = self._app(LEITOR, "LEITOR")
        self.assertEqual([e.label for e in app.expander],
                         ["📋 Meta de cada dia de produção (40 dias)"])
        self.assertEqual(len(app.get("plotly_chart")), 1)
        vazio = AppTest.from_function(_tela, args=(LEITOR, "LEITOR"), default_timeout=30)
        with patch("core.arranque.carregar_arranque", return_value=[]):
            vazio.run()
        self.assertFalse(vazio.exception, vazio.exception)


if __name__ == "__main__":
    unittest.main()
