import os
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from sqlalchemy import select, text

from core.auth import aprovar_solicitacao, criar_usuario, provisionar_administrador
from database.audit_store import auditoria
from database.cnq_store import (
    ENTIDADE_CUSTO,
    ETAPAS_DPE,
    TIPO_CHARGEBACK,
    TIPO_CONTENCAO,
    TIPO_GARANTIA,
    atualizar_lancamento,
    cancelar_lancamento,
    concluir_revisao,
    converter_valor,
    criar_lancamento,
    desfazer_ultima_etapa,
    inserir_lancamento_conexao,
    listar_lancamentos,
    registrar_etapa,
    versao_custos,
)
from database.engine import (
    DATABASE_URL_SECRET,
    REQUIRE_SHARED_DATABASE_SECRET,
    _inicializar_esquema_para_url,
    engine_para_url,
    inicializar_esquema,
)
from database.master_data import atualizar_registro, criar_registro, listar_registros

ADMIN = "admin@example.com"
QUALIDADE = "qualidade@example.com"
LEITOR = "leitor@example.com"
MOTIVO = "Correção de teste"


class ValorTests(unittest.TestCase):
    def test_brazilian_and_numeric_values(self):
        for entrada, esperado in (
            ("1.234,56", "1234.56"), ("R$ 1.234", "1234.00"), ("1234.5", "1234.50"),
            ("14052,8", "14052.80"), (14052.8, "14052.80"), (1.234, "1.23"),
            (Decimal("812"), "812.00"), ("1.234.567,89", "1234567.89"),
        ):
            with self.subTest(entrada=entrada):
                self.assertEqual(converter_valor(entrada), Decimal(esperado))

    def test_invalid_values(self):
        for entrada in ("", None, "abc", 0, -5, "0,001", "nan", float("inf"), "999999999999"):
            with self.subTest(entrada=entrada), self.assertRaisesRegex(ValueError, "Valor"):
                converter_valor(entrada)


class BancoTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.database_url = "sqlite:///" + (Path(self.temp_dir.name) / "cnq.db").as_posix()
        self.env_patch = patch.dict(
            os.environ,
            {DATABASE_URL_SECRET: self.database_url, REQUIRE_SHARED_DATABASE_SECRET: "false"},
        )
        self.env_patch.start()
        inicializar_esquema()
        provisionar_administrador("Admin", ADMIN, "SenhaSegura!123")

    def tearDown(self):
        self.env_patch.stop()
        engine_para_url(self.database_url).dispose()
        self.temp_dir.cleanup()


class CustosStoreTests(BancoTests):
    def setUp(self):
        super().setUp()
        for nome, email, perfil in (("Qualidade", QUALIDADE, "QUALIDADE"),
                                    ("Leitor", LEITOR, "LEITOR")):
            aprovar_solicitacao(criar_usuario(nome, email, "SenhaSegura!456"), ADMIN, perfil)
        self.vw = criar_registro(
            "clientes", {"codigo": "VW", "descricao": "Volkswagen", "centro_custo": "1038"}, ADMIN)
        self.gm = criar_registro(
            "clientes", {"codigo": "GM", "descricao": "GM", "centro_custo": "1387"}, ADMIN)
        self.terceiros = {r["codigo"]: r["id"] for r in listar_registros("terceiros", ADMIN)}

    def dados(self, **extra):
        return {"ano": 2026, "mes": 3, "cliente_id": self.vw, "tipo": TIPO_CONTENCAO,
                "terceiro_id": self.terceiros["RBW"], "valor": "1.787,50",
                "descricao": "Conector LDS destravado", **extra}

    def criar(self, **extra):
        return criar_lancamento(self.dados(**extra), QUALIDADE)

    def obter(self, lancamento_id):
        return next(r for r in listar_lancamentos(LEITOR, incluir_cancelados=True)
                    if r["id"] == lancamento_id)

    def test_accounts_come_from_client_and_stay_editable(self):
        vw = self.obter(self.criar())
        self.assertEqual([vw[c] for c in ("ent", "conta", "sub_conta", "centro_custo", "ref")],
                         ["P010", "7000", "07221", "1038", "1038"])
        self.assertEqual((vw["valor"], vw["empresa"], vw["contrato"]), (1787.5, "RBW", True))
        gm = self.obter(self.criar(cliente_id=self.gm))
        self.assertEqual((gm["centro_custo"], gm["ref"]), ("1387", "1387"))
        outro = self.obter(self.criar(centro_custo="2000", descricao="Outro centro"))
        self.assertEqual((outro["centro_custo"], outro["ref"]), ("2000", "2000"))

    def test_invalid_accounts_and_missing_cost_center(self):
        for campo, valor in (("ent", "PO10"), ("conta", "70"), ("sub_conta", "7221"),
                             ("centro_custo", "10A8")):
            with self.subTest(campo=campo), self.assertRaises(ValueError):
                self.criar(**{campo: valor})
        sem_centro = criar_registro("clientes", {"codigo": "YAPP", "descricao": "Yapp"}, ADMIN)
        with self.assertRaisesRegex(ValueError, "YAPP não tem centro de custo"):
            self.criar(cliente_id=sem_centro)

    def test_required_fields(self):
        for campo, valor in (("ano", None), ("mes", 13), ("cliente_id", None), ("tipo", "FRETE"),
                             ("valor", "0"), ("descricao", "  "), ("cn_id", 999),
                             ("terceiro_id", 999)):
            with self.subTest(campo=campo), self.assertRaises(ValueError):
                self.criar(**{campo: valor})
        with self.assertRaisesRegex(ValueError, "desconhecidos: contrato"):
            self.criar(contrato=True)
        self.assertEqual(listar_lancamentos(LEITOR), [])

    def test_third_party_only_for_external_containment(self):
        for tipo in (TIPO_GARANTIA, TIPO_CHARGEBACK):
            with self.subTest(tipo=tipo), self.assertRaisesRegex(ValueError, "débitos do cliente"):
                self.criar(tipo=tipo)
            linha = self.obter(self.criar(tipo=tipo, terceiro_id=None))
            self.assertEqual((linha["empresa"], linha["contrato"], linha["proxima_etapa"]),
                             ("CLIENTE", True, None))

    def test_contract_is_a_snapshot_of_the_authorized_list(self):
        fora = criar_registro("terceiros", {"codigo": "XPTO", "descricao": "Xpto"}, ADMIN)
        antigo = self.criar(terceiro_id=fora)
        self.assertFalse(self.obter(antigo)["contrato"])
        atualizar_registro("terceiros", fora, {"autorizado": True}, ADMIN, motivo=MOTIVO)
        atualizar_lancamento(antigo, {"observacao": "nota"}, QUALIDADE, motivo=MOTIVO)
        self.assertFalse(self.obter(antigo)["contrato"])
        self.assertTrue(self.obter(self.criar(terceiro_id=fora, descricao="Novo"))["contrato"])
        atualizar_lancamento(antigo, {"terceiro_id": self.terceiros["RBW"]}, QUALIDADE,
                             motivo=MOTIVO)
        self.assertTrue(self.obter(antigo)["contrato"])

    def test_repeated_entry_is_refused_until_canceled(self):
        primeiro = self.criar()
        with self.assertRaisesRegex(ValueError, f"já foi lançado .Custo #{primeiro}."):
            self.criar(descricao="CONECTOR lds destravado")
        outro = self.criar(descricao="Outra ocorrência")
        with self.assertRaisesRegex(ValueError, "já foi lançado"):
            atualizar_lancamento(outro, {"descricao": "Conector LDS destravado"}, QUALIDADE,
                                 motivo=MOTIVO)
        cancelar_lancamento(primeiro, QUALIDADE, motivo=MOTIVO)
        self.criar()

    def test_update_audits_and_client_change_moves_cost_center(self):
        custo = self.criar(referencia="kpm 11003450")
        self.assertEqual(self.obter(custo)["referencia"], "KPM 11003450")
        self.assertEqual(
            atualizar_lancamento(custo, {"cliente_id": self.gm, "valor": "10,00"}, QUALIDADE,
                                 motivo=MOTIVO), 4)
        linha = self.obter(custo)
        self.assertEqual((linha["cliente"], linha["centro_custo"], linha["ref"], linha["valor"]),
                         ("GM", "1387", "1387", 10.0))
        self.assertEqual(atualizar_lancamento(custo, {"valor": 10}, QUALIDADE, motivo=MOTIVO), 0)
        with self.assertRaises(ValueError):
            atualizar_lancamento(custo, {"valor": 11}, QUALIDADE, motivo="")
        with engine_para_url(self.database_url).connect() as conexao:
            registros = conexao.execute(
                select(auditoria.c.campo, auditoria.c.valor_antigo, auditoria.c.valor_novo,
                       auditoria.c.motivo)
                .where(auditoria.c.entidade_tipo == ENTIDADE_CUSTO,
                       auditoria.c.tipo_alteracao == "EDIÇÃO")).all()
        self.assertIn(("Cliente", "VW", "GM", MOTIVO), registros)
        self.assertIn(("Valor", "1787.50", "10.00", MOTIVO), registros)

    def test_canceled_entry_is_hidden_and_locked(self):
        custo = self.criar()
        cancelar_lancamento(custo, QUALIDADE, motivo=MOTIVO)
        self.assertEqual(listar_lancamentos(LEITOR), [])
        self.assertEqual(self.obter(custo)["motivo_cancelamento"], MOTIVO)
        for acao in (
            lambda: atualizar_lancamento(custo, {"valor": 1}, QUALIDADE, motivo=MOTIVO),
            lambda: cancelar_lancamento(custo, QUALIDADE, motivo=MOTIVO),
            lambda: registrar_etapa(custo, 1, date(2026, 3, 1), "Felipe", QUALIDADE),
        ):
            with self.assertRaisesRegex(ValueError, "já cancelado"):
                acao()

    def test_review_flag(self):
        with engine_para_url(self.database_url).begin() as conexao:
            custo = inserir_lancamento_conexao(
                conexao, self.dados(cliente_id=self.gm, centro_custo="1038"), QUALIDADE,
                pendencia="GM com centro de custo 1038")
        self.assertEqual(self.obter(custo)["pendencia"], "GM com centro de custo 1038")
        concluir_revisao(custo, QUALIDADE, motivo="Conferido com Finanças")
        self.assertEqual(self.obter(custo)["pendencia"], "")
        with self.assertRaisesRegex(ValueError, "não tem pendência"):
            concluir_revisao(custo, QUALIDADE, motivo=MOTIVO)

    def test_dpe_steps_follow_order_and_dates(self):
        custo = self.criar()
        self.assertEqual(self.obter(custo)["proxima_etapa"], 1)
        with self.assertRaisesRegex(ValueError, "Registre antes a etapa 1"):
            registrar_etapa(custo, 2, date(2026, 3, 2), "Felipe", QUALIDADE)
        registrar_etapa(custo, 1, date(2026, 3, 5), "Felipe", QUALIDADE)
        with self.assertRaisesRegex(ValueError, "anterior à da etapa 1"):
            registrar_etapa(custo, 2, date(2026, 3, 4), "Felipe", QUALIDADE)
        registrar_etapa(custo, 2, date(2026, 3, 10), "Marcelo", QUALIDADE)
        with self.assertRaisesRegex(ValueError, "posterior à da etapa 2"):
            registrar_etapa(custo, 1, date(2026, 3, 11), "Felipe", QUALIDADE, motivo=MOTIVO)
        with self.assertRaisesRegex(ValueError, "motivo"):
            registrar_etapa(custo, 1, date(2026, 3, 6), "Felipe", QUALIDADE)
        registrar_etapa(custo, 1, date(2026, 3, 6), "Felipe", QUALIDADE, motivo=MOTIVO)
        linha = self.obter(custo)
        self.assertEqual(linha["proxima_etapa"], 3)
        self.assertEqual(linha["etapas"][1], {"data": date(2026, 3, 6), "responsavel": "Felipe"})
        for argumentos in ((3, date.today() + timedelta(days=5), "Felipe"),
                           (3, None, "Felipe"), (3, date(2026, 3, 12), " "),
                           (7, date(2026, 3, 12), "Felipe")):
            with self.subTest(argumentos=argumentos), self.assertRaises(ValueError):
                registrar_etapa(custo, *argumentos, QUALIDADE)
        for etapa in range(3, len(ETAPAS_DPE) + 1):
            registrar_etapa(custo, etapa, date(2026, 3, 12), "Felipe", QUALIDADE)
        self.assertIsNone(self.obter(custo)["proxima_etapa"])
        self.assertEqual(desfazer_ultima_etapa(custo, QUALIDADE, motivo=MOTIVO), 6)
        self.assertEqual(self.obter(custo)["proxima_etapa"], 6)

    def test_dpe_only_for_third_parties(self):
        garantia = self.criar(tipo=TIPO_GARANTIA, terceiro_id=None)
        with self.assertRaisesRegex(ValueError, "só para serviço de terceiros"):
            registrar_etapa(garantia, 1, date(2026, 3, 1), "Felipe", QUALIDADE)
        custo = self.criar()
        registrar_etapa(custo, 1, date(2026, 3, 1), "Felipe", QUALIDADE)
        with self.assertRaisesRegex(ValueError, "etapas da DPE"):
            atualizar_lancamento(custo, {"terceiro_id": None}, QUALIDADE, motivo=MOTIVO)

    def test_reader_only_reads_and_version_changes(self):
        antes = versao_custos()
        custo = self.criar()
        self.assertNotEqual(versao_custos(), antes)
        self.assertEqual(len(listar_lancamentos(LEITOR, ano=2026)), 1)
        self.assertEqual(listar_lancamentos(LEITOR, ano=2025), [])
        for acao in (
            lambda: criar_lancamento(self.dados(), LEITOR),
            lambda: atualizar_lancamento(custo, {"valor": 1}, LEITOR, motivo=MOTIVO),
            lambda: cancelar_lancamento(custo, LEITOR, motivo=MOTIVO),
            lambda: registrar_etapa(custo, 1, date(2026, 3, 1), "X", LEITOR),
            lambda: desfazer_ultima_etapa(custo, LEITOR, motivo=MOTIVO),
            lambda: concluir_revisao(custo, LEITOR, motivo=MOTIVO),
        ):
            with self.assertRaises(PermissionError):
                acao()


class MigracaoTests(BancoTests):
    def test_existing_database_gets_cost_centers_and_third_parties(self):
        criar_registro("clientes", {"codigo": "VW", "descricao": "Volkswagen"}, ADMIN)
        criar_registro("clientes", {"codigo": "GM", "descricao": "GM", "centro_custo": "9999"},
                       ADMIN)
        engine = engine_para_url(self.database_url)
        with engine.begin() as conexao:  # volta ao banco de antes deste ciclo
            for comando in (
                "DROP TABLE cnq_dpe_etapas", "DROP TABLE cnq_lancamentos",
                "DROP TABLE md_terceiros",
                "DELETE FROM qmax_schema_migracoes "
                "WHERE versao IN ('md_cadastros_v3', 'cnq_cadastros_iniciais_v1')",
            ):
                conexao.execute(text(comando))
        _inicializar_esquema_para_url.cache_clear()
        inicializar_esquema()
        centros = {r["codigo"]: r["centro_custo"] for r in listar_registros("clientes", ADMIN)}
        self.assertEqual(centros, {"VW": "1038", "GM": "9999"})  # não sobrescreve
        self.assertEqual(
            {r["codigo"]: r["autorizado"] for r in listar_registros("terceiros", ADMIN)},
            {"QS GM SCS": True, "RBW": True, "AL MIRANDA": True})


if __name__ == "__main__":
    unittest.main()
