import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import core.auth as auth
from core.auth import (
    LIMITE_TENTATIVAS_LOGIN,
    PERFIS_USUARIO,
    PERMISSOES,
    LoginBloqueadoError,
    alterar_perfil_usuario,
    aprovar_solicitacao,
    autenticar_usuario,
    criar_usuario,
    desativar_usuario,
    exigir_permissao,
    listar_usuarios,
    provisionar_administrador,
    reativar_usuario,
    tem_permissao,
    usuario_ativo,
)
from database.audit_store import auditoria
from database.engine import (
    DATABASE_URL_SECRET,
    REQUIRE_SHARED_DATABASE_SECRET,
    engine_para_url,
    inicializar_esquema,
)

SENHA_ADMIN = "SenhaSegura!123"
SENHA_USUARIO = "SenhaSegura!456"


class AuthTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.database_url = (
            "sqlite:///" + (Path(self.temp_dir.name) / "auth.db").as_posix()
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
        provisionar_administrador("Admin", "admin@example.com", SENHA_ADMIN)

    def tearDown(self):
        self.env_patch.stop()
        engine_para_url(self.database_url).dispose()
        engine_para_url.cache_clear()
        self.temp_dir.cleanup()

    def _criar_ativo(self, email: str, perfil: str = "QUALIDADE") -> int:
        usuario_id = criar_usuario("Pessoa", email, SENHA_USUARIO)
        aprovar_solicitacao(usuario_id, "admin@example.com", perfil)
        return usuario_id

    def _id_admin(self) -> int:
        return int(usuario_ativo("admin@example.com")["id"])

    # --- Matriz de permissões -------------------------------------------

    def test_permission_matrix_only_references_known_profiles(self):
        for permissao, perfis in PERMISSOES.items():
            with self.subTest(permissao=permissao):
                self.assertTrue(perfis)
                self.assertTrue(set(perfis).issubset(PERFIS_USUARIO))

    def test_tem_permissao_follows_matrix(self):
        self.assertTrue(tem_permissao({"perfil": "ADMIN"}, "cn.administrar"))
        self.assertFalse(tem_permissao({"perfil": "QUALIDADE"}, "cn.administrar"))
        self.assertTrue(tem_permissao({"perfil": "QUALIDADE"}, "custos.importar"))
        self.assertFalse(tem_permissao({"perfil": "LEITOR"}, "custos.importar"))
        self.assertFalse(tem_permissao(None, "cn.ver"))
        with self.assertRaisesRegex(ValueError, "Permissão desconhecida"):
            tem_permissao({"perfil": "ADMIN"}, "nao.existe")

    def test_exigir_permissao_checks_profile_on_server(self):
        self._criar_ativo("leitor@example.com", "LEITOR")
        with engine_para_url(self.database_url).connect() as conexao:
            self.assertEqual(
                exigir_permissao(conexao, "leitor@example.com", "cn.ver")["email"],
                "leitor@example.com",
            )
            with self.assertRaises(PermissionError):
                exigir_permissao(conexao, "leitor@example.com", "cn.editar")
            with self.assertRaises(PermissionError):
                exigir_permissao(conexao, "desconhecido@example.com", "cn.ver")

    # --- Desativação / reativação ---------------------------------------

    def test_deactivated_user_loses_access_and_can_be_reactivated(self):
        usuario_id = self._criar_ativo("pessoa@example.com")
        with self.assertRaisesRegex(ValueError, "motivo"):
            desativar_usuario(usuario_id, "admin@example.com", "   ")

        desativar_usuario(usuario_id, "admin@example.com", "Desligamento da empresa")

        self.assertIsNone(usuario_ativo("pessoa@example.com"))
        self.assertIsNone(autenticar_usuario("pessoa@example.com", SENHA_USUARIO))
        with engine_para_url(self.database_url).connect() as conexao:
            with self.assertRaises(PermissionError):
                exigir_permissao(conexao, "pessoa@example.com", "cn.ver")
        inativos = listar_usuarios("admin@example.com", "INATIVO")
        self.assertEqual(inativos["email"].tolist(), ["pessoa@example.com"])

        reativar_usuario(usuario_id, "admin@example.com", "Retorno ao setor")
        self.assertIsNotNone(usuario_ativo("pessoa@example.com"))

        with engine_para_url(self.database_url).connect() as conexao:
            motivos = {
                (linha.campo, linha.motivo)
                for linha in conexao.execute(
                    auditoria.select().where(
                        auditoria.c.entidade_id == "pessoa@example.com"
                    )
                )
            }
        self.assertIn(("Usuário desativado", "Desligamento da empresa"), motivos)
        self.assertIn(("Usuário reativado", "Retorno ao setor"), motivos)

    def test_admin_cannot_deactivate_self_or_last_admin(self):
        with self.assertRaisesRegex(ValueError, "própria conta"):
            desativar_usuario(self._id_admin(), "admin@example.com", "Teste de regra")

        outro_admin = self._criar_ativo("admin2@example.com", "ADMIN")
        # Com dois admins, um pode desativar o outro...
        desativar_usuario(outro_admin, "admin@example.com", "Mudança de função")
        # ...mas o último ADMIN ativo não pode perder o perfil.
        reativar_usuario(outro_admin, "admin@example.com", "Retorno de função")
        desativar_usuario(self._id_admin(), "admin2@example.com", "Rodízio de admins")
        with self.assertRaisesRegex(ValueError, "último administrador"):
            alterar_perfil_usuario(
                outro_admin, "admin2@example.com", "LEITOR", "Rebaixar o último admin"
            )

    def test_profile_change_requires_reason(self):
        usuario_id = self._criar_ativo("pessoa@example.com", "LEITOR")
        with self.assertRaisesRegex(ValueError, "motivo"):
            alterar_perfil_usuario(usuario_id, "admin@example.com", "QUALIDADE", "")
        alterar_perfil_usuario(
            usuario_id, "admin@example.com", "QUALIDADE", "Assumiu a função de auditor"
        )
        self.assertEqual(usuario_ativo("pessoa@example.com")["perfil"], "QUALIDADE")
        with engine_para_url(self.database_url).connect() as conexao:
            evento = conexao.execute(
                auditoria.select()
                .where(auditoria.c.campo == "Perfil alterado")
                .order_by(auditoria.c.id.desc())
            ).mappings().first()
        self.assertEqual(evento["motivo"], "Assumiu a função de auditor")
        self.assertEqual(evento["modulo"], "ACESSO")
        self.assertEqual(evento["entidade_id"], "pessoa@example.com")
        self.assertEqual(evento["usuario"], "admin@example.com")

    # --- Bloqueio de login ----------------------------------------------

    def _eventos(self) -> list[tuple[str, str]]:
        with engine_para_url(self.database_url).connect() as conexao:
            return [
                (linha.campo, linha.detalhe)
                for linha in conexao.execute(
                    auditoria.select()
                    .where(auditoria.c.tipo_alteracao == "EVENTO")
                    .order_by(auditoria.c.id)
                )
            ]

    def _falhar_login(self, email: str, vezes: int) -> None:
        for _ in range(vezes):
            self.assertIsNone(autenticar_usuario(email, "SenhaErrada!0000"))

    def test_login_is_blocked_after_repeated_failures_even_with_right_password(self):
        self._falhar_login("admin@example.com", LIMITE_TENTATIVAS_LOGIN)
        with self.assertRaises(LoginBloqueadoError):
            autenticar_usuario("admin@example.com", SENHA_ADMIN)
        self.assertIn("Login bloqueado", {tipo for tipo, _ in self._eventos()})

    def test_lockout_expires_after_window(self):
        self._falhar_login("admin@example.com", LIMITE_TENTATIVAS_LOGIN)
        # A auditoria é somente inserção; simula a passagem do tempo
        # adiantando o relógio usado na verificação do bloqueio.
        depois_da_janela = (
            auth.agora_utc() + auth.JANELA_BLOQUEIO_LOGIN + auth.timedelta(minutes=1)
        )
        with patch("core.auth.agora_utc", return_value=depois_da_janela):
            self.assertIsNotNone(
                autenticar_usuario("admin@example.com", SENHA_ADMIN)
            )

    def test_successful_login_resets_failure_counter(self):
        self._falhar_login("admin@example.com", LIMITE_TENTATIVAS_LOGIN - 1)
        self.assertIsNotNone(autenticar_usuario("admin@example.com", SENHA_ADMIN))
        self._falhar_login("admin@example.com", LIMITE_TENTATIVAS_LOGIN - 1)
        self.assertIsNotNone(autenticar_usuario("admin@example.com", SENHA_ADMIN))

    def test_unknown_email_also_runs_bcrypt_and_is_rate_limited(self):
        with patch("core.auth.bcrypt.checkpw", wraps=auth.bcrypt.checkpw) as checkpw:
            self.assertIsNone(
                autenticar_usuario("ninguem@example.com", "QualquerSenha!123")
            )
        self.assertEqual(checkpw.call_count, 1)
        self._falhar_login("ninguem@example.com", LIMITE_TENTATIVAS_LOGIN - 1)
        with self.assertRaises(LoginBloqueadoError):
            autenticar_usuario("ninguem@example.com", "QualquerSenha!123")
        # O bloqueio de um e-mail não afeta os demais.
        self.assertIsNotNone(autenticar_usuario("admin@example.com", SENHA_ADMIN))

    # --- Compatibilidade --------------------------------------------------

    def test_calibration_store_reexports_same_auth_objects(self):
        import database.calibration_store as calibration_store

        self.assertIs(calibration_store.usuarios, auth.usuarios)
        self.assertIs(calibration_store.autenticar_usuario, auth.autenticar_usuario)
        self.assertIs(calibration_store._exigir_perfil, auth.exigir_perfil)


if __name__ == "__main__":
    unittest.main()
