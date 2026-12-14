import os
from datetime import datetime
from decimal import Decimal
from io import BytesIO
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import openpyxl
from sqlalchemy import func, inspect, select

from core.auth import aprovar_solicitacao, criar_usuario, provisionar_administrador
from database.audit_store import MODULO_CADASTROS, auditoria
from database.engine import (
    DATABASE_URL_SECRET,
    REQUIRE_SHARED_DATABASE_SECRET,
    engine_para_url,
    inicializar_esquema,
    schema_migracoes,
)
from database.master_data import CADASTROS, listar_registros, obter_registro
from database.master_data_import import (
    AJUSTE,
    AVISO,
    ERRO,
    executar_carga,
    ler_planilha,
    montar_plano,
    planejar_carga,
)

ADMIN = "admin@example.com"
QUALIDADE = "qualidade@example.com"

CABECALHO_PNS = [
    "PN APTIV", "52210610", "PN APTIV2", "FAMILIA", "LTGS.FRONTEND", "CLIENTE",
    "PROJETO", "PLANTA", "DESENHO APTIV", "DESENHO CLIENTE", "PESOS IMDS", "Nº Mesa",
    "DOCUMENTO CRIAÇÃO", "DESCRIÇÃO VW IMDS", "STATUS", "DOCUMENTO OBSOLECÊNCIA",
]


def _pn(pn, cliente_pn, familia, cliente, projeto, status, *, desc="Chicote",
        peso="10.5", doc="-"):
    return [pn, cliente_pn, pn, familia, desc, cliente, projeto, "PLANTA", "D-" + pn,
            "DC-" + pn, peso, None, "NA", desc, status, doc]


def planilha_exemplo() -> bytes:
    livro = openpyxl.Workbook()
    aba = livro.active
    aba.title = "CADASTROS PNs"
    aba.append(CABECALHO_PNS)
    for linha in (
        _pn("100", "5U0A", "BODY (MY28)", "VW", "VW230/1/7", "ATIVO"),
        _pn("100", "5U0B", "BODY(MY28)", "VW", "VW230/1/7", "OBSOLETO"),
        _pn("200", "5U0C", "BODY MY28", "GM", "GEM JCCC-B", "OBSOLETO", doc="CN 123"),
        _pn("300", "5U0D", "INTRUMENT PAINEL (IP)", "VW", "CABO MASSA", None),
        _pn("400", "5U0E", "ROOF", "PLASTIC OMNIUM", "VW23X-GP", "ATIVO"),
        _pn("401", "5U0F", "ROOF", "SMP", "VW23X-GP", "ATIVO"),
        _pn("500", "5U0G", "ROOF", "GM", "DUPLO", "ATIVO"),
        _pn("501", "5U0H", "ROOF", "VW", "DUPLO", "ATIVO"),
        _pn("BAD:1", "5U0I", "ROOF", "GM", "GEM JCCC-B", "ATIVO"),
        _pn("600", "5U0J", "ROOF", "GM", "GEM JCCC-B", "BLOQUEADO", peso="abc"),
    ):
        aba.append(linha)
    ppap = livro.create_sheet("PPAP")
    ppap.append([None, None, None, "PPAP"])
    ppap.append([])
    ppap.append(["ACESSAR BASE"])
    ppap.append(["RELATÓRIO", "PN CLIENTE", "PN APTIV", "REVISÃO DESENHO APTIV",
                 "DATA PROGRAMADA", "DATA ENVIO", "APROVAÇÃO CLIENTE"])
    ppap.append(["1/21", "5U0A", "100", "5", datetime(2021, 1, 1), datetime(2021, 1, 1), "APROVADO"])
    ppap.append(["2/23", "5U0A", "100", "7", datetime(2023, 1, 1), datetime(2023, 1, 1), "APROVADO"])
    ppap.append(["3/24", "5U0A", "100", "9", datetime(2024, 1, 1), datetime(2024, 1, 1), "EM ANDAMENTO"])
    ppap.append(["4/22", "5U0D", "300", "2", datetime(2022, 1, 1), None, "APROVADO"])
    saida = BytesIO()
    livro.save(saida)
    return saida.getvalue()


REFERENCIAS = [
    ("GM BSUV", "BODY BSUV", "GM GEM-50M"),
    ("GM BSUV", "ROOF BSUV", "GM GEM 50M"),
    ("Todas as famílias", "GERAL", "afeta todas as familias"),
    ("VW", "YAPP", "VW YAPP-15M"),
]


class PlanoCargaTests(unittest.TestCase):
    def setUp(self):
        pns, ppap = ler_planilha(planilha_exemplo())
        self.plano = montar_plano(pns, ppap, REFERENCIAS, "exemplo.xlsx")
        self.pns = {item["codigo"]: item for item in self.plano.part_numbers}
        self.pendencias = self.plano.tabela_pendencias()

    def _mensagens(self, tipo, codigo):
        filtro = (self.pendencias["Tipo"] == tipo) & (self.pendencias["Código"] == codigo)
        return " | ".join(self.pendencias[filtro]["Mensagem"])

    def test_clients_projects_and_decided_adjustments(self):
        self.assertEqual([c["codigo"] for c in self.plano.clientes], ["VW", "GM"])
        projetos = {p["codigo"]: p for p in self.plano.projetos}
        self.assertEqual(set(projetos), {"VW230/1/7", "GEM JCCC-B", "VW", "VW23X-GP"})
        self.assertEqual(projetos["VW23X-GP"]["cliente_codigo"], "VW")
        self.assertEqual(projetos["VW"]["descricao"], "Projeto VW não especificado na planilha")
        self.assertIn("PLASTIC OMNIUM, SMP", self._mensagens(AJUSTE, "VW23X-GP"))
        self.assertIn("projeto VW", self._mensagens(AJUSTE, "CABO MASSA"))
        self.assertIn("mais de um cliente", self._mensagens(ERRO, "DUPLO"))

    def test_families_are_unified_and_typo_fixed(self):
        familias = {f["codigo"] for f in self.plano.familias}
        self.assertEqual(familias, {"BODY (MY28)", "INSTRUMENT PANEL (IP)", "ROOF"})
        self.assertIn("BODY MY28", self._mensagens(AJUSTE, "BODY (MY28)"))
        self.assertIn("corrigida", self._mensagens(AJUSTE, "INTRUMENT PAINEL (IP)"))

    def test_part_numbers_rules(self):
        self.assertEqual(set(self.pns), {"100", "200", "300", "400", "401", "600"})
        pn = self.pns["100"]
        self.assertEqual(
            (pn["pn_cliente"], pn["revisao"], pn["ativo"], pn["peso_imds_g"],
             pn["familia_codigo"], pn["desenho_aptiv"]),
            ("5U0A / 5U0B", "7", True, Decimal("10.5000"), "BODY (MY28)", "D-100"),
        )
        self.assertIn("divergentes", self._mensagens(AVISO, "100"))
        self.assertFalse(self.pns["200"]["ativo"])
        self.assertEqual(
            self.pns["200"]["motivo_desativacao"],
            "Obsoleto na planilha de carga inicial: CN 123",
        )
        self.assertEqual(
            (self.pns["300"]["projeto_codigo"], self.pns["300"]["familia_codigo"],
             self.pns["300"]["ativo"], self.pns["300"]["revisao"]),
            ("VW", "INSTRUMENT PANEL (IP)", True, "2"),
        )
        self.assertIn("Sem status", self._mensagens(AVISO, "300"))
        self.assertFalse(self.pns["600"]["ativo"])
        self.assertIsNone(self.pns["600"]["peso_imds_g"])
        self.assertIn("Peso IMDS inválido", self._mensagens(AVISO, "600"))
        self.assertIn("Família ou projeto", self._mensagens(ERRO, "500"))
        self.assertTrue(self._mensagens(ERRO, "BAD:1"))

    def test_lines_come_from_cn_references(self):
        self.assertEqual(
            self.plano.linhas,
            [
                {"codigo": "GM GEM-50M", "descricao": "BODY BSUV / ROOF BSUV"},
                {"codigo": "VW YAPP-15M", "descricao": "YAPP"},
            ],
        )

    def test_invalid_files_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "planilha Excel"):
            ler_planilha(b"isto nao e excel")
        livro = openpyxl.Workbook()
        saida = BytesIO()
        livro.save(saida)
        with self.assertRaisesRegex(ValueError, "CADASTROS PNs"):
            ler_planilha(saida.getvalue())


class ExecucaoCargaTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.database_url = "sqlite:///" + (Path(self.temp_dir.name) / "carga.db").as_posix()
        self.env_patch = patch.dict(
            os.environ,
            {DATABASE_URL_SECRET: self.database_url, REQUIRE_SHARED_DATABASE_SECRET: "false"},
        )
        self.env_patch.start()
        inicializar_esquema()
        provisionar_administrador("Admin", ADMIN, "SenhaSegura!123")
        aprovar_solicitacao(
            criar_usuario("Qualidade", QUALIDADE, "SenhaSegura!456"), ADMIN, "QUALIDADE"
        )

    def tearDown(self):
        self.env_patch.stop()
        engine_para_url(self.database_url).dispose()
        engine_para_url.cache_clear()
        self.temp_dir.cleanup()

    def test_only_admin_can_plan_or_execute(self):
        with self.assertRaises(PermissionError):
            planejar_carga(planilha_exemplo(), "exemplo.xlsx", QUALIDADE)
        plano = planejar_carga(planilha_exemplo(), "exemplo.xlsx", ADMIN)
        with self.assertRaises(PermissionError):
            executar_carga(plano, QUALIDADE)

    def test_load_creates_records_with_audit_and_can_be_repeated(self):
        plano = planejar_carga(planilha_exemplo(), "exemplo.xlsx", ADMIN)
        criados = executar_carga(plano, ADMIN)
        self.assertEqual(
            {k: criados[k] for k in ("clientes", "projetos", "familias", "part_numbers")},
            {"clientes": 2, "projetos": 4, "familias": 3, "part_numbers": 6},
        )
        # As linhas das referências de CN já foram criadas pela migração do
        # catálogo da CN (ciclo 0.4): a carga as encontra como existentes.
        self.assertEqual(criados["linhas"], 0)
        self.assertGreater(plano.existentes["linhas"], 30)

        pn = next(r for r in listar_registros("part_numbers", ADMIN) if r["codigo"] == "100")
        projeto = obter_registro("projetos", pn["projeto_id"], ADMIN)
        cliente = obter_registro("clientes", projeto["cliente_id"], ADMIN)
        self.assertEqual((projeto["codigo"], cliente["codigo"], cliente["descricao"]),
                         ("VW230/1/7", "VW", "Volkswagen"))
        self.assertEqual((pn["pn_cliente"], pn["revisao"]), ("5U0A / 5U0B", "7"))

        inativo = next(
            r for r in listar_registros("part_numbers", ADMIN, incluir_inativos=True)
            if r["codigo"] == "200"
        )
        self.assertEqual(
            (inativo["ativo"], inativo["desativado_por"], inativo["motivo_desativacao"]),
            (False, ADMIN, "Obsoleto na planilha de carga inicial: CN 123"),
        )

        with engine_para_url(self.database_url).connect() as conexao:
            # Só a carga feita pelo ADMIN (a migração do catálogo da CN também
            # registra importações, com o usuário "sistema").
            por_tipo = dict(conexao.execute(
                select(auditoria.c.tipo_alteracao, func.count())
                .where(auditoria.c.modulo == MODULO_CADASTROS, auditoria.c.usuario == ADMIN)
                .group_by(auditoria.c.tipo_alteracao)
            ).all())
            motivo = conexao.execute(
                select(auditoria.c.motivo).where(
                    auditoria.c.modulo == MODULO_CADASTROS,
                    auditoria.c.usuario == ADMIN,
                    auditoria.c.tipo_alteracao == "IMPORTAÇÃO",
                ).limit(1)
            ).scalar_one()
        self.assertEqual(por_tipo["IMPORTAÇÃO"], sum(criados.values()))
        self.assertEqual(por_tipo["DESATIVAÇÃO"], 2)
        self.assertEqual(motivo, "Carga inicial da planilha exemplo.xlsx")

        # Segunda carga: nada novo, nada alterado.
        replanejado = planejar_carga(planilha_exemplo(), "exemplo.xlsx", ADMIN)
        self.assertEqual(replanejado.existentes["part_numbers"], 6)
        self.assertEqual(sum(len(replanejado.itens(k)) for k in criados), 0)
        self.assertEqual(sum(executar_carga(plano, ADMIN).values()), 0)


class MigracaoCadastrosV2Tests(unittest.TestCase):
    def test_v1_tables_get_new_columns_and_optional_fields_keeping_data(self):
        with tempfile.TemporaryDirectory() as pasta:
            caminho = Path(pasta) / "v1.db"
            comuns = (
                "id INTEGER PRIMARY KEY, codigo VARCHAR(60) NOT NULL, "
                "codigo_chave VARCHAR(60) NOT NULL UNIQUE, descricao VARCHAR(300) NOT NULL, "
                "ativo BOOLEAN NOT NULL, criado_em DATETIME NOT NULL, "
                "criado_por VARCHAR(320) NOT NULL, atualizado_em DATETIME NOT NULL, "
                "atualizado_por VARCHAR(320) NOT NULL, desativado_em DATETIME, "
                "desativado_por VARCHAR(320), motivo_desativacao VARCHAR(500)"
            )
            conexao = sqlite3.connect(caminho)
            conexao.executescript(f"""
                CREATE TABLE md_clientes ({comuns});
                CREATE TABLE md_projetos ({comuns},
                    cliente_id INTEGER NOT NULL REFERENCES md_clientes (id),
                    fase VARCHAR(40) NOT NULL, data_sop DATE);
                CREATE TABLE md_part_numbers ({comuns},
                    projeto_id INTEGER NOT NULL REFERENCES md_projetos (id),
                    familia_id INTEGER NOT NULL, linha_padrao_id INTEGER,
                    revisao VARCHAR(20) NOT NULL, custo_padrao NUMERIC(14, 4));
                INSERT INTO md_clientes VALUES (1, 'VW', 'VW', 'Volkswagen', 1,
                    '2026-12-10 10:00:00', 'a@x.com', '2026-12-10 10:00:00', 'a@x.com',
                    NULL, NULL, NULL);
                INSERT INTO md_projetos VALUES (1, 'P1', 'P1', 'Projeto', 1,
                    '2026-12-10 10:00:00', 'a@x.com', '2026-12-10 10:00:00', 'a@x.com',
                    NULL, NULL, NULL, 1, 'SÉRIE', NULL);
                INSERT INTO md_part_numbers VALUES (1, 'PN1', 'PN1', 'Chicote', 1,
                    '2026-12-10 10:00:00', 'a@x.com', '2026-12-10 10:00:00', 'a@x.com',
                    NULL, NULL, NULL, 1, 1, NULL, 'A', 12.5);
            """)
            conexao.commit()
            conexao.close()

            url = "sqlite:///" + caminho.as_posix()
            try:
                inicializar_esquema(url)
                engine = engine_para_url(url)
                colunas = {
                    c["name"]: c for c in inspect(engine).get_columns("md_part_numbers")
                }
                self.assertTrue(
                    {"pn_cliente", "desenho_aptiv", "desenho_cliente", "peso_imds_g"}
                    <= set(colunas)
                )
                self.assertTrue(colunas["revisao"]["nullable"])
                fase = next(c for c in inspect(engine).get_columns("md_projetos")
                            if c["name"] == "fase")
                self.assertTrue(fase["nullable"])
                indices = {i["name"] for i in inspect(engine).get_indexes("md_part_numbers")}
                self.assertIn("ix_md_part_numbers_projeto_id", indices)
                tabela = CADASTROS["part_numbers"].tabela
                with engine.connect() as conexao:
                    linha = conexao.execute(
                        select(tabela.c.codigo, tabela.c.revisao, tabela.c.custo_padrao,
                               tabela.c.projeto_id)
                    ).one()
                    aplicada = conexao.execute(
                        select(schema_migracoes.c.versao).where(
                            schema_migracoes.c.versao == "md_cadastros_v2"
                        )
                    ).scalar_one_or_none()
                self.assertEqual(tuple(linha), ("PN1", "A", Decimal("12.5000"), 1))
                self.assertEqual(aplicada, "md_cadastros_v2")
            finally:
                engine_para_url(url).dispose()
                engine_para_url.cache_clear()


if __name__ == "__main__":
    unittest.main()
