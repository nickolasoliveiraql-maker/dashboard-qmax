import os
from datetime import date, time
from decimal import Decimal
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from sqlalchemy import delete, inspect, select
from sqlalchemy.exc import DBAPIError

from core.auth import aprovar_solicitacao, criar_usuario, provisionar_administrador
from database.audit_store import MODULO_CADASTROS, auditoria
from database.engine import (
    DATABASE_URL_SECRET,
    REQUIRE_SHARED_DATABASE_SECRET,
    engine_para_url,
    inicializar_esquema,
)
from database.master_data import (
    CADASTROS,
    atualizar_registro,
    contar_em_cadastros,
    criar_registro,
    desativar_registro,
    listar_registros,
    normalizar_codigo_cadastro,
    obter_registro,
    opcoes_referencia,
    reativar_registro,
)

ADMIN = "admin@example.com"
QUALIDADE = "qualidade@example.com"
LEITOR = "leitor@example.com"


class CadastrosMestresTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.database_url = (
            "sqlite:///" + (Path(self.temp_dir.name) / "cadastros.db").as_posix()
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
        for nome, email, perfil in (
            ("Qualidade", QUALIDADE, "QUALIDADE"),
            ("Leitor", LEITOR, "LEITOR"),
        ):
            pessoa = criar_usuario(nome, email, "SenhaSegura!456")
            aprovar_solicitacao(pessoa, ADMIN, perfil)

    def tearDown(self):
        self.env_patch.stop()
        engine_para_url(self.database_url).dispose()
        engine_para_url.cache_clear()
        self.temp_dir.cleanup()

    # -- auxiliares ---------------------------------------------------------

    def _auditoria(self, entidade_id=None):
        consulta = (
            select(
                auditoria.c.entidade_tipo,
                auditoria.c.entidade_id,
                auditoria.c.campo,
                auditoria.c.valor_antigo,
                auditoria.c.valor_novo,
                auditoria.c.tipo_alteracao,
                auditoria.c.motivo,
            )
            .where(auditoria.c.modulo == MODULO_CADASTROS)
            .order_by(auditoria.c.id)
        )
        if entidade_id is not None:
            consulta = consulta.where(auditoria.c.entidade_id == entidade_id)
        with engine_para_url(self.database_url).connect() as conexao:
            return [tuple(linha) for linha in conexao.execute(consulta)]

    def _cadeia_pn(self):
        cliente = criar_registro("clientes", {"codigo": "vw", "descricao": "Volkswagen"}, QUALIDADE)
        projeto = criar_registro(
            "projetos",
            {"codigo": "POLO-27", "descricao": "Polo 2027", "cliente_id": cliente,
             "fase": "série", "data_sop": "2027-03-01"},
            QUALIDADE,
        )
        familia = criar_registro("familias", {"codigo": "MOTOR", "descricao": "Chicote motor"}, QUALIDADE)
        linha = criar_registro(
            "linhas",
            {"codigo": "L01", "descricao": "Linha 1", "meta_ftq": "98,5", "meta_ppm": 150},
            QUALIDADE,
        )
        pn = criar_registro(
            "part_numbers",
            {"codigo": "5G1.971.111.A", "descricao": "Chicote motor Polo",
             "projeto_id": projeto, "familia_id": familia, "linha_padrao_id": linha,
             "revisao": "B", "custo_padrao": "123,45"},
            QUALIDADE,
        )
        return cliente, projeto, familia, linha, pn

    # -- estrutura ----------------------------------------------------------

    def test_tables_are_created_with_common_columns(self):
        nomes = set(inspect(engine_para_url(self.database_url)).get_table_names())
        esperadas = {cadastro.tabela.name for cadastro in CADASTROS.values()}
        self.assertEqual(
            esperadas,
            {"md_clientes", "md_programas", "md_projetos", "md_familias", "md_linhas",
             "md_produtos", "md_part_numbers", "md_postos", "md_turnos", "md_defeitos",
             "md_setores", "md_nao_conformidades", "md_colaboradores", "md_terceiros"},
        )
        self.assertTrue(esperadas <= nomes)
        colunas = {
            coluna["name"]
            for coluna in inspect(engine_para_url(self.database_url)).get_columns(
                "md_part_numbers"
            )
        }
        self.assertTrue(
            {"codigo", "codigo_chave", "ativo", "motivo_desativacao", "projeto_id",
             "familia_id", "linha_padrao_id", "revisao", "custo_padrao"} <= colunas
        )

    def test_code_normalization_and_validation(self):
        self.assertEqual(normalizar_codigo_cadastro("  l01 -  p03 "), "L01 - P03")
        for invalido in ("", "POSTO:L01", "ÁREA", "-L01", "X" * 61):
            with self.assertRaises(ValueError):
                normalizar_codigo_cadastro(invalido)

    # -- criação ------------------------------------------------------------

    def test_create_full_chain_converts_values_and_audits(self):
        _, projeto, _, linha, pn = self._cadeia_pn()

        registro = obter_registro("part_numbers", pn, QUALIDADE)
        self.assertEqual(registro["codigo"], "5G1.971.111.A")
        self.assertEqual(registro["custo_padrao"], Decimal("123.4500"))
        self.assertTrue(registro["ativo"])
        self.assertNotIn("codigo_chave", registro)
        self.assertEqual(obter_registro("projetos", projeto, ADMIN)["data_sop"], date(2027, 3, 1))
        self.assertEqual(obter_registro("projetos", projeto, ADMIN)["fase"], "SÉRIE")
        self.assertEqual(obter_registro("linhas", linha, ADMIN)["meta_ftq"], Decimal("98.5000"))

        trilha = self._auditoria("5G1.971.111.A")
        self.assertIn(
            ("PART NUMBER", "5G1.971.111.A", "Projeto", "", "POLO-27", "CRIAÇÃO", ""),
            trilha,
        )
        self.assertIn(
            ("PART NUMBER", "5G1.971.111.A", "Custo padrão (R$)", "", "123.45", "CRIAÇÃO", ""),
            trilha,
        )

    def test_duplicate_code_is_rejected_even_with_different_separators(self):
        criar_registro("linhas", {"codigo": "L01-P01", "descricao": "A"}, ADMIN)
        for codigo in ("l01-p01", "L01 P01", "L01P01"):
            with self.assertRaisesRegex(ValueError, "Já existe"):
                criar_registro("linhas", {"codigo": codigo, "descricao": "B"}, ADMIN)

    def test_required_fields_options_ranges_and_unknown_fields(self):
        cliente = criar_registro("clientes", {"codigo": "GM", "descricao": "General Motors"}, ADMIN)
        casos = [
            ("projetos", {"codigo": "P1", "descricao": "x", "fase": "SÉRIE"}, "cliente"),
            ("projetos", {"codigo": "P1", "descricao": "x", "cliente_id": cliente, "fase": "BETA"}, "Fase"),
            ("projetos", {"codigo": "P1", "descricao": "x", "cliente_id": 999, "fase": "SÉRIE"}, "não encontrado"),
            ("linhas", {"codigo": "L9", "descricao": "x", "meta_ftq": "101"}, "maior que 100"),
            ("linhas", {"codigo": "L9", "descricao": "x", "meta_ppm": "abc"}, "número"),
            ("linhas", {"codigo": "L9", "descricao": ""}, "descrição"),
            ("linhas", {"codigo": "L9", "descricao": "x", "cor": "azul"}, "desconhecidos"),
            ("turnos", {"codigo": "T1", "descricao": "x", "hora_inicio": "06:00", "hora_fim": "06:00"}, "iguais"),
            ("turnos", {"codigo": "T1", "descricao": "x", "hora_inicio": "25:00", "hora_fim": "06:00"}, "HH:MM"),
        ]
        for chave, dados, mensagem in casos:
            with self.subTest(chave=chave, dados=dados):
                with self.assertRaisesRegex(ValueError, mensagem):
                    criar_registro(chave, dados, ADMIN)

        turno = criar_registro(
            "turnos",
            {"codigo": "T3", "descricao": "Noite", "hora_inicio": "22:00", "hora_fim": "06:00"},
            ADMIN,
        )
        self.assertEqual(obter_registro("turnos", turno, ADMIN)["hora_fim"], time(6, 0))
        defeito = criar_registro(
            "defeitos",
            {"codigo": "D01", "descricao": "Terminal mal cravado",
             "categoria": "máquina", "criticidade": "alta", "aplica_ftq": True},
            ADMIN,
        )
        registro = obter_registro("defeitos", defeito, LEITOR)
        self.assertEqual((registro["categoria"], registro["aplica_ftq"], registro["aplica_scrap"]),
                         ("MÁQUINA", True, False))

    def test_reference_to_inactive_record_is_rejected(self):
        cliente = criar_registro("clientes", {"codigo": "VW", "descricao": "Volkswagen"}, ADMIN)
        desativar_registro("clientes", cliente, ADMIN, motivo="Cliente encerrado")
        with self.assertRaisesRegex(ValueError, "inativo"):
            criar_registro(
                "projetos",
                {"codigo": "P1", "descricao": "x", "cliente_id": cliente, "fase": "SÉRIE"},
                ADMIN,
            )

    # -- permissões ---------------------------------------------------------

    def test_reader_can_list_but_not_write_and_does_not_see_cost(self):
        *_, pn = self._cadeia_pn()

        self.assertNotIn("custo_padrao", obter_registro("part_numbers", pn, LEITOR))
        self.assertNotIn("custo_padrao", listar_registros("part_numbers", LEITOR)[0])
        self.assertIn("custo_padrao", listar_registros("part_numbers", QUALIDADE)[0])

        with self.assertRaises(PermissionError):
            criar_registro("familias", {"codigo": "F2", "descricao": "x"}, LEITOR)
        with self.assertRaises(PermissionError):
            atualizar_registro("part_numbers", pn, {"descricao": "Novo"}, LEITOR, motivo="Correção")
        with self.assertRaises(PermissionError):
            desativar_registro("part_numbers", pn, LEITOR, motivo="Sem uso")
        with self.assertRaises(PermissionError):
            listar_registros("clientes", "anonimo@example.com")

    # -- edição ---------------------------------------------------------------

    def test_update_requires_reason_audits_changes_and_keeps_code(self):
        _, _, _, linha, pn = self._cadeia_pn()
        linha_2 = criar_registro("linhas", {"codigo": "L02", "descricao": "Linha 2"}, ADMIN)

        with self.assertRaisesRegex(ValueError, "código não pode"):
            atualizar_registro("part_numbers", pn, {"codigo": "X"}, ADMIN, motivo="Correção")
        with self.assertRaisesRegex(ValueError, "não editáveis"):
            atualizar_registro("part_numbers", pn, {"ativo": False}, ADMIN, motivo="Correção")
        with self.assertRaisesRegex(ValueError, "motivo"):
            atualizar_registro("part_numbers", pn, {"revisao": "C"}, ADMIN, motivo="")

        # Sem mudança real não exige motivo nem audita.
        self.assertEqual(
            atualizar_registro(
                "part_numbers", pn,
                {"revisao": "B", "custo_padrao": "123.45", "linha_padrao_id": linha},
                ADMIN, motivo="",
            ),
            0,
        )
        alterados = atualizar_registro(
            "part_numbers", pn,
            {"revisao": "C", "linha_padrao_id": linha_2, "custo_padrao": "130"},
            QUALIDADE, motivo="CN 123 alterou a revisão",
        )
        self.assertEqual(alterados, 3)
        registro = obter_registro("part_numbers", pn, ADMIN)
        self.assertEqual((registro["revisao"], registro["linha_padrao_id"]), ("C", linha_2))
        self.assertEqual(registro["atualizado_por"], QUALIDADE)

        edicoes = [linha for linha in self._auditoria("5G1.971.111.A") if linha[5] == "EDIÇÃO"]
        self.assertEqual(
            sorted(edicoes),
            sorted([
                ("PART NUMBER", "5G1.971.111.A", "Revisão vigente", "B", "C", "EDIÇÃO", "CN 123 alterou a revisão"),
                ("PART NUMBER", "5G1.971.111.A", "Linha padrão", "L01", "L02", "EDIÇÃO", "CN 123 alterou a revisão"),
                ("PART NUMBER", "5G1.971.111.A", "Custo padrão (R$)", "123.45", "130", "EDIÇÃO", "CN 123 alterou a revisão"),
            ]),
        )

    def test_keeping_an_inactive_reference_is_allowed_but_new_one_is_not(self):
        cliente, projeto, familia, linha, pn = self._cadeia_pn()
        desativar_registro("part_numbers", pn, ADMIN, motivo="Fim de série")
        desativar_registro("familias", familia, ADMIN, motivo="Família extinta")
        reativar_registro_erro = None
        try:
            reativar_registro("part_numbers", pn, ADMIN, motivo="Reposição")
        except ValueError as erro:
            reativar_registro_erro = str(erro)
        self.assertIn("Família MOTOR está inativo", reativar_registro_erro)

        with self.assertRaisesRegex(ValueError, "Reative"):
            atualizar_registro("part_numbers", pn, {"revisao": "D"}, ADMIN, motivo="Correção")

    # -- desativação / reativação --------------------------------------------

    def test_deactivate_blocks_active_children_and_reactivation_respects_parent(self):
        cliente, projeto, familia, linha, pn = self._cadeia_pn()

        with self.assertRaisesRegex(ValueError, "1 em Projetos"):
            desativar_registro("clientes", cliente, ADMIN, motivo="Cliente encerrado")
        with self.assertRaisesRegex(ValueError, "motivo"):
            desativar_registro("part_numbers", pn, ADMIN, motivo="")

        desativar_registro("part_numbers", pn, ADMIN, motivo="Fim de série")
        desativar_registro("projetos", projeto, ADMIN, motivo="Projeto encerrado")
        desativar_registro("clientes", cliente, ADMIN, motivo="Cliente encerrado")
        with self.assertRaisesRegex(ValueError, "já está inativo"):
            desativar_registro("clientes", cliente, ADMIN, motivo="Cliente encerrado")

        self.assertEqual(listar_registros("clientes", LEITOR), [])
        inativo = listar_registros("clientes", LEITOR, incluir_inativos=True)[0]
        self.assertEqual(
            (inativo["ativo"], inativo["desativado_por"], inativo["motivo_desativacao"]),
            (False, ADMIN, "Cliente encerrado"),
        )
        self.assertEqual(opcoes_referencia("clientes", ADMIN), {})

        with self.assertRaisesRegex(ValueError, "Cliente VW está inativo"):
            reativar_registro("projetos", projeto, ADMIN, motivo="Projeto retomado")
        reativar_registro("clientes", cliente, ADMIN, motivo="Cliente retomado")
        reativar_registro("projetos", projeto, ADMIN, motivo="Projeto retomado")
        self.assertEqual(opcoes_referencia("clientes", ADMIN), {cliente: "VW — Volkswagen"})
        reativado = obter_registro("clientes", cliente, ADMIN)
        self.assertIsNone(reativado["motivo_desativacao"])

        situacao = [
            linha[2:] for linha in self._auditoria("VW") if linha[2] == "Situação"
        ]
        self.assertEqual(
            situacao,
            [
                ("Situação", "Ativo", "Inativo", "DESATIVAÇÃO", "Cliente encerrado"),
                ("Situação", "Inativo", "Ativo", "REATIVAÇÃO", "Cliente retomado"),
            ],
        )

    def test_search_filters_code_and_description(self):
        criar_registro("familias", {"codigo": "MOTOR", "descricao": "Chicote do motor"}, ADMIN)
        criar_registro("familias", {"codigo": "PAINEL", "descricao": "Chicote do painel"}, ADMIN)
        self.assertEqual(
            [r["codigo"] for r in listar_registros("familias", LEITOR, busca="painel")],
            ["PAINEL"],
        )
        self.assertEqual(
            [r["codigo"] for r in listar_registros("familias", LEITOR, busca="chicote")],
            ["MOTOR", "PAINEL"],
        )

    def test_search_includes_customer_pn_and_counts_across_registers(self):
        self._cadeia_pn()
        atualizar_registro(
            "part_numbers",
            listar_registros("part_numbers", ADMIN)[0]["id"],
            {"pn_cliente": "2GJ970244N / 2GJ970244A"},
            ADMIN,
            motivo="Inclusão do PN cliente",
        )
        self.assertEqual(
            [r["codigo"] for r in listar_registros("part_numbers", LEITOR, busca="970244a")],
            ["5G1.971.111.A"],
        )
        self.assertEqual(contar_em_cadastros(LEITOR, "2GJ970244N"), {"part_numbers": 1})
        self.assertEqual(
            contar_em_cadastros(LEITOR, "polo"),
            {"projetos": 1, "part_numbers": 1},
        )
        self.assertEqual(contar_em_cadastros(LEITOR, "   "), {})
        with self.assertRaises(PermissionError):
            contar_em_cadastros("anonimo@example.com", "polo")

    def test_audit_trail_of_master_data_is_append_only(self):
        criar_registro("familias", {"codigo": "MOTOR", "descricao": "Chicote do motor"}, ADMIN)
        with self.assertRaises(DBAPIError):
            with engine_para_url(self.database_url).begin() as conexao:
                conexao.execute(
                    delete(auditoria).where(auditoria.c.modulo == MODULO_CADASTROS)
                )
        self.assertTrue(self._auditoria("MOTOR"))


if __name__ == "__main__":
    unittest.main()
