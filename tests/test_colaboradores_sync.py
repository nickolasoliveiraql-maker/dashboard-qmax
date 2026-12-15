import os
from io import BytesIO
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import openpyxl
from sqlalchemy import func, inspect, select

from core.auth import aprovar_solicitacao, criar_usuario, provisionar_administrador
from database.audit_store import MODULO_CADASTROS, auditoria
from database.colaboradores_sync import executar_sincronizacao, planejar_sincronizacao
from database.engine import (
    DATABASE_URL_SECRET,
    REQUIRE_SHARED_DATABASE_SECRET,
    engine_para_url,
    inicializar_esquema,
)
from database.master_data import CADASTROS, desativar_registro, listar_registros

ADMIN = "admin@example.com"
QUALIDADE = "qualidade@example.com"
LEITOR = "leitor@example.com"

CABECALHO = ["REGISTRO", "NOME", "CIDADE", "SEXO", "ADMISSÃO", "TIME_NATURAL(LOCAÇÃO)",
             "TURNO", "SUPERVISOR", "COORDENADOR", "LÍDER", "HI", "HI_TIPO", "SITUACAO",
             "FÉRIAS", "FUNÇÃO"]


def pessoa(registro, nome, *, supervisor="--", coordenador="--", lider="--",
           turno="1º TURNO", situacao="ATIVO", funcao="MONTADOR"):
    return [registro, nome, "Pinhal", "M", "01/01/2020", "LINHA 1", turno, supervisor,
            coordenador, lider, "14HI", "DIRETO", situacao, "--", funcao]


def exportacao(linhas) -> bytes:
    livro = openpyxl.Workbook()
    aba = livro.active
    aba.title = "MO"
    aba.append(CABECALHO)
    for linha in linhas:
        aba.append(linha)
    saida = BytesIO()
    livro.save(saida)
    return saida.getvalue()


BASE = [
    pessoa(100, "Ana Gerente", funcao="SUPERVISOR"),
    pessoa(200, "Bruno Líder", supervisor="ANA GERENTE", funcao="LIDER"),
    pessoa(300, "Carla Operadora", supervisor="Ana Gerente", lider="BRUNO LIDER"),
    pessoa(400, "Davi Operador", supervisor="ANA GERENTE", lider="BRUNO LÍDER",
           coordenador="Fora da Lista", situacao="BE - Auxilio Doença"),
    pessoa(400, "Davi Duplicado"),
]


class SincronizacaoColaboradoresTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.database_url = "sqlite:///" + (Path(self.temp_dir.name) / "rh.db").as_posix()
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

    def sincronizar(self, linhas, arquivo="rh.xlsx", usuario=QUALIDADE):
        plano = planejar_sincronizacao(exportacao(linhas), arquivo, usuario)
        return plano, executar_sincronizacao(plano, usuario)

    def colaboradores(self, incluir_inativos=True):
        registros = listar_registros("colaboradores", ADMIN, incluir_inativos=incluir_inativos)
        codigo = {r["id"]: r["codigo"] for r in registros}
        return {
            r["codigo"]: {
                **r,
                "lider": codigo.get(r["lider_id"]),
                "supervisor": codigo.get(r["supervisor_id"]),
                "coordenador": codigo.get(r["coordenador_id"]),
            }
            for r in registros
        }

    def test_first_sync_creates_people_with_hierarchy_and_minimal_data(self):
        plano, resultado = self.sincronizar(BASE)
        self.assertEqual(resultado["novos"], 4)
        mensagens = " | ".join(plano.tabela_pendencias()["Mensagem"])
        self.assertIn("Matrícula repetida", mensagens)
        self.assertIn("Coordenador 'Fora da Lista' não está na exportação", mensagens)

        pessoas = self.colaboradores()
        carla = pessoas["300"]
        self.assertEqual((carla["descricao"], carla["lider"], carla["supervisor"]),
                         ("Carla Operadora", "200", "100"))
        # Nome com/sem acento e maiúsculas/minúsculas é o mesmo líder.
        self.assertEqual(pessoas["400"]["lider"], "200")
        self.assertEqual(pessoas["400"]["situacao"], "BE - Auxilio Doença")
        self.assertIsNone(pessoas["400"]["coordenador"])
        self.assertIsNone(pessoas["100"]["supervisor"])  # "--" = vazio
        self.assertEqual(pessoas["100"]["area"], "LINHA 1")
        colunas = {c["name"] for c in inspect(engine_para_url(self.database_url))
                   .get_columns("md_colaboradores")}
        self.assertFalse({"cidade", "sexo", "admissao"} & colunas)

    def test_later_syncs_update_deactivate_and_reactivate(self):
        self.sincronizar(BASE)
        mudou = [
            pessoa(100, "Ana Gerente", funcao="SUPERVISOR"),
            pessoa(200, "Bruno Líder", supervisor="ANA GERENTE", turno="2º TURNO",
                   funcao="LIDER"),
            pessoa(300, "Carla Operadora", supervisor="Ana Gerente", lider="ANA GERENTE"),
        ]  # Davi saiu; Bruno mudou de turno; Carla mudou de líder
        plano, resultado = self.sincronizar(mudou, "rh_janeiro.xlsx")
        self.assertEqual(
            (plano.alterados, plano.hierarquias_alteradas, plano.desativados),
            (1, 1, 1),
        )
        self.assertEqual(
            resultado,
            {"novos": 0, "alterados": 1, "hierarquias_alteradas": 1, "reativados": 0,
             "desativados": 1},
        )
        pessoas = self.colaboradores()
        self.assertEqual(pessoas["200"]["turno"], "2º TURNO")
        self.assertEqual(pessoas["300"]["lider"], "100")
        self.assertFalse(pessoas["400"]["ativo"])
        self.assertEqual(pessoas["400"]["motivo_desativacao"],
                         "Ausente na exportação do RH (rh_janeiro.xlsx).")

        # Mesma exportação de novo: nada a fazer.
        repetido = planejar_sincronizacao(exportacao(mudou), "rh_janeiro.xlsx", QUALIDADE)
        self.assertFalse(repetido.tem_mudancas)

        _, resultado = self.sincronizar(BASE, "rh_fevereiro.xlsx")
        self.assertEqual(resultado["reativados"], 1)
        self.assertTrue(self.colaboradores()["400"]["ativo"])

        with engine_para_url(self.database_url).connect() as conexao:
            motivos = set(conexao.execute(
                select(auditoria.c.motivo).where(
                    auditoria.c.modulo == MODULO_CADASTROS,
                    auditoria.c.entidade_tipo == "COLABORADOR",
                    auditoria.c.campo == "Líder",
                )
            ).scalars())
        self.assertIn("Sincronização com a exportação do RH (rh_janeiro.xlsx).", motivos)

    def test_permissions_and_leader_with_team_cannot_be_deactivated_manually(self):
        with self.assertRaises(PermissionError):
            planejar_sincronizacao(exportacao(BASE), "rh.xlsx", LEITOR)
        self.sincronizar(BASE, usuario=ADMIN)
        bruno = next(r for r in listar_registros("colaboradores", ADMIN) if r["codigo"] == "200")
        with self.assertRaisesRegex(ValueError, "em Colaboradores"):
            desativar_registro("colaboradores", bruno["id"], ADMIN, motivo="Desligado")

    def test_invalid_file_and_missing_columns(self):
        with self.assertRaisesRegex(ValueError, "planilha Excel"):
            planejar_sincronizacao(b"nada", "x.xlsx", QUALIDADE)
        livro = openpyxl.Workbook()
        livro.active.append(["NOME", "TURNO"])
        saida = BytesIO()
        livro.save(saida)
        with self.assertRaisesRegex(ValueError, "REGISTRO e NOME"):
            planejar_sincronizacao(saida.getvalue(), "x.xlsx", QUALIDADE)

    def test_new_registers_exist(self):
        nomes = set(inspect(engine_para_url(self.database_url)).get_table_names())
        self.assertTrue({"md_setores", "md_nao_conformidades", "md_colaboradores"} <= nomes)
        self.assertEqual(CADASTROS["colaboradores"].campo("lider_id").referencia,
                         "colaboradores")
        with engine_para_url(self.database_url).connect() as conexao:
            self.assertEqual(
                conexao.execute(select(func.count()).select_from(
                    CADASTROS["setores"].tabela)).scalar_one(),
                0,
            )


if __name__ == "__main__":
    unittest.main()
