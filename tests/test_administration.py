import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

from core.administration import SECAO_PERFIS, SECAO_SOLICITACOES, SECOES
from core.auth import (
    aprovar_solicitacao,
    criar_usuario,
    listar_usuarios,
    provisionar_administrador,
)
from database.engine import (
    DATABASE_URL_SECRET,
    REQUIRE_SHARED_DATABASE_SECRET,
    engine_para_url,
    inicializar_esquema,
)

ADMIN = "admin@example.com"
LEITOR = "leitor@example.com"
PENDENTE = "pendente@example.com"


def _tela(email, perfil):
    from core.administration import render_administracao_global

    render_administracao_global({"email": email, "perfil": perfil, "nome": "Teste"})


class TelaAdministracaoTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.database_url = (
            "sqlite:///" + (Path(self.temp_dir.name) / "admin.db").as_posix()
        )
        self.env_patch = patch.dict(
            os.environ,
            {
                DATABASE_URL_SECRET: self.database_url,
                REQUIRE_SHARED_DATABASE_SECRET: "false",
            },
        )
        self.env_patch.start()
        inicializar_esquema()
        provisionar_administrador("Admin", ADMIN, "SenhaSegura!123")
        self.leitor_id = criar_usuario("Leitor", LEITOR, "SenhaSegura!456")
        aprovar_solicitacao(self.leitor_id, ADMIN, "LEITOR")
        self.pendente_id = criar_usuario("Pendente", PENDENTE, "SenhaSegura!789")

    def tearDown(self):
        self.env_patch.stop()
        engine_para_url(self.database_url).dispose()
        engine_para_url.cache_clear()
        self.temp_dir.cleanup()

    def _app(self, email=ADMIN, perfil="ADMIN"):
        app = AppTest.from_function(_tela, args=(email, perfil), default_timeout=30)
        app.run()
        self.assertFalse(app.exception, app.exception)
        return app

    def _abrir(self, app, secao):
        app.session_state["qmax_abas_administracao"] = secao
        app.run()
        self.assertFalse(app.exception, app.exception)

    def test_every_section_opens_for_admin(self):
        app = self._app()
        for secao in SECOES:
            with self.subTest(secao=secao):
                self._abrir(app, secao)
                self.assertEqual([e.value for e in app.error], [])

    def test_other_profiles_are_blocked(self):
        for perfil in ("LEITOR", "QUALIDADE"):
            with self.subTest(perfil=perfil):
                app = self._app(LEITOR, perfil)
                self.assertIn("Somente o perfil ADMIN", app.error[0].value)
                self.assertEqual(len(app.dataframe), 0)

    def test_approval_requires_confirmation_and_shows_message(self):
        app = self._app()
        self._abrir(app, SECAO_SOLICITACOES)
        self.assertTrue(app.button(key="aprovar_usuario_cal").disabled)
        app.selectbox(key="perfil_solicitacao_cal").set_value("LEITOR")
        app.checkbox(key=f"confirmar_decisao_acesso_cal_{self.pendente_id}").check().run()
        app.button(key="aprovar_usuario_cal").click().run()
        self.assertFalse(app.exception, app.exception)
        self.assertIn("Usuário aprovado.", [s.value for s in app.success])
        ativos = listar_usuarios(ADMIN, "ATIVO").set_index("email")
        self.assertEqual(ativos.loc[PENDENTE, "perfil"], "LEITOR")

    def test_profile_change_requires_reason(self):
        app = self._app()
        self._abrir(app, SECAO_PERFIS)
        app.selectbox(key="novo_perfil_cal").set_value("QUALIDADE").run()
        app.checkbox(key=f"confirmar_perfil_cal_{self.leitor_id}_QUALIDADE").check().run()
        self.assertTrue(app.button(key="salvar_perfil_cal").disabled)
        app.text_input(key="motivo_alterar_perfil_admin").input("Mudou de função").run()
        app.button(key="salvar_perfil_cal").click().run()
        self.assertFalse(app.exception, app.exception)
        self.assertIn("Perfil atualizado.", [s.value for s in app.success])
        ativos = listar_usuarios(ADMIN, "ATIVO").set_index("email")
        self.assertEqual(ativos.loc[LEITOR, "perfil"], "QUALIDADE")


if __name__ == "__main__":
    unittest.main()
