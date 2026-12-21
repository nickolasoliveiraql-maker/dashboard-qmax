import os
from datetime import date
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from sqlalchemy import func, select

from core.auth import aprovar_solicitacao, criar_usuario, provisionar_administrador
from database.audit_store import auditoria
from database.engine import (
    DATABASE_URL_SECRET,
    REQUIRE_SHARED_DATABASE_SECRET,
    engine_para_url,
    inicializar_esquema,
)
from database.organograma_store import (
    NIVEL_FOLGA,
    NIVEL_LIMITE,
    NIVEL_LIVRE,
    NIVEL_SOBRECARGA,
    adicionar_pessoa,
    atualizar_atividade,
    atualizar_pessoa,
    cancelar_atividade,
    carregar_semana,
    copiar_semana_anterior,
    criar_atividade,
    definir_semana,
    historico_carga,
    listar_equipe,
    nivel_carga,
    org_atividades,
    registrar_realizados,
    segunda_feira,
    semana_deslocada,
    versao_organograma,
)

ADMIN = "admin@example.com"
QUALIDADE = "qualidade@example.com"
LEITOR = "leitor@example.com"

# Semana 51 da planilha real: (dia, horas, responsáveis).
SEMANA_51 = [
    (1, 3, "NG"), (2, 2, "N"), (3, 1, "N"), (4, "1,3", "NG"), (5, 1, "NG"),
    (1, "1,3", "G"), (2, 4, "G"), (4, 1, "N"), (5, 1, "NG"),
    (1, 6, "N"), (2, 1, "N"), (5, 1, "N"), (1, "0,4", "G"),
]


class RegrasPurasTests(unittest.TestCase):
    def test_load_levels(self):
        for horas, jornada, nivel in (
            (0, 8, NIVEL_LIVRE), (0, 0, NIVEL_LIVRE), (7.1, 8, NIVEL_FOLGA),
            (7.2, 8, NIVEL_LIMITE), (8, 8, NIVEL_LIMITE), (8.01, 8, NIVEL_SOBRECARGA),
            (1, 0, NIVEL_SOBRECARGA), (0.1 + 0.2, 0.3, NIVEL_LIMITE),
        ):
            with self.subTest(horas=horas, jornada=jornada):
                self.assertEqual(nivel_carga(horas, jornada), nivel)

    def test_iso_weeks_cross_year_and_reject_missing_week(self):
        self.assertEqual(segunda_feira(2026, 51), date(2026, 12, 14))
        self.assertEqual(semana_deslocada(2026, 53, 1), (2027, 1))
        self.assertEqual(semana_deslocada(2027, 1, -1), (2026, 53))
        with self.assertRaisesRegex(ValueError, "semana 53 não existe em 2027"):
            segunda_feira(2027, 53)


class OrganogramaStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.database_url = "sqlite:///" + (Path(self.temp_dir.name) / "org.db").as_posix()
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
        self.n = adicionar_pessoa("n", "Nickolas", QUALIDADE)
        self.g = adicionar_pessoa("G", "Giovana", QUALIDADE)

    def tearDown(self):
        self.env_patch.stop()
        engine_para_url(self.database_url).dispose()
        engine_para_url.cache_clear()
        self.temp_dir.cleanup()

    def _semana_51(self):
        ids = {"N": [self.n], "G": [self.g], "NG": [self.n, self.g]}
        return [
            criar_atividade(2026, 51, dia, f"Atividade {i}", horas, ids[quem], QUALIDADE)
            for i, (dia, horas, quem) in enumerate(SEMANA_51)
        ]

    def _auditorias(self, *filtros):
        with engine_para_url(self.database_url).connect() as conexao:
            return conexao.execute(select(auditoria).where(*filtros)).mappings().all()

    def test_shared_activity_counts_full_hours_like_the_spreadsheet(self):
        self._semana_51()
        carga = carregar_semana(LEITOR, 2026, 51)["carga"]
        totais = carga.groupby("sigla")["horas"].sum().round(2).to_dict()
        self.assertEqual(totais, {"N": 18.3, "G": 12.0})
        self.assertAlmostEqual(carga["horas"].sum(), 30.3)
        segunda = carga[(carga["sigla"] == "N") & (carga["dia"] == 1)].iloc[0]
        self.assertEqual((segunda["horas"], segunda["excesso"], segunda["nivel"]),
                         (9.0, 1.0, NIVEL_SOBRECARGA))

    def test_only_management_edits_and_reader_consults(self):
        atividade = self._semana_51()[0]
        antes = versao_organograma()
        for operacao in (
            lambda: adicionar_pessoa("X", "Xavier", LEITOR),
            lambda: atualizar_pessoa(self.n, LEITOR, motivo="Tentativa", ativo=False),
            lambda: definir_semana(2026, 51, LEITOR, objetivo="Outro"),
            lambda: criar_atividade(2026, 51, 1, "Outra", 1, [self.n], LEITOR),
            lambda: atualizar_atividade(atividade, LEITOR, motivo="Tentativa", horas=1),
            lambda: cancelar_atividade(atividade, LEITOR, motivo="Tentativa"),
            lambda: copiar_semana_anterior(2026, 52, LEITOR),
        ):
            with self.assertRaises(PermissionError):
                operacao()
        self.assertEqual(versao_organograma(), antes)
        self.assertEqual(len(listar_equipe(LEITOR)), 2)

    def test_validations(self):
        def criar(dia=1, descricao="Tarefa", horas=1, pessoas=None, semana=51):
            criar_atividade(2026, semana, dia, descricao, horas,
                            [self.n] if pessoas is None else pessoas, QUALIDADE)

        for mensagem, valores in (
            ("Dia inválido", {"dia": 6}), ("Atividade", {"descricao": "  "}),
            ("Horas", {"horas": 0}), ("Horas", {"horas": 25}), ("Horas", {"horas": "abc"}),
            ("Horas", {"horas": "nan"}), ("pelo menos uma pessoa", {"pessoas": []}),
            ("pessoas ativas", {"pessoas": [999]}), ("não existe", {"semana": 54}),
        ):
            with self.subTest(valores=valores), self.assertRaisesRegex(ValueError, mensagem):
                criar(**valores)
        with self.assertRaisesRegex(ValueError, "já é usada por Nickolas"):
            adicionar_pessoa("N", "Nair", QUALIDADE)
        with self.assertRaisesRegex(ValueError, "cinco dias"):
            adicionar_pessoa("X", "Xavier", QUALIDADE, jornada=[8, 8])
        self.assertEqual(carregar_semana(LEITOR, 2026, 51)["atividades"], [])

    def test_update_requires_reason_and_is_audited(self):
        atividade = criar_atividade(2026, 51, 1, "Dimensional", 3, [self.n], QUALIDADE)
        with self.assertRaisesRegex(ValueError, "motivo"):
            atualizar_atividade(atividade, QUALIDADE, motivo="", horas=2)
        alterados = atualizar_atividade(
            atividade, QUALIDADE, motivo="Replanejado na reunião", dia=2, horas="2,5",
            descricao="Dimensional", pessoas=[self.g])
        self.assertEqual(alterados, 3)  # a descrição não mudou
        linha = carregar_semana(LEITOR, 2026, 51)["atividades"][0]
        self.assertEqual((linha["dia"], linha["horas"], linha["pessoas"]), (2, 2.5, [self.g]))
        self.assertEqual(atualizar_atividade(
            atividade, QUALIDADE, motivo="Sem mudança real", horas=2.5, pessoas=[self.g]), 0)
        registros = self._auditorias(auditoria.c.motivo == "Replanejado na reunião")
        self.assertEqual(
            {r["campo"].split(" — ")[1]: (r["valor_antigo"], r["valor_novo"]) for r in registros
             if "Horas" not in r["campo"]},
            {"Dia": ("Segunda", "Terça"), "Pessoas": ("N", "G")})

    def test_cancelled_activity_leaves_plan_but_stays_in_database(self):
        atividade = criar_atividade(2026, 51, 1, "Postagem", 6, [self.n], QUALIDADE)
        cancelar_atividade(atividade, QUALIDADE, motivo="Não será mais feita")
        self.assertEqual(carregar_semana(LEITOR, 2026, 51)["atividades"], [])
        with engine_para_url(self.database_url).connect() as conexao:
            self.assertEqual(
                conexao.execute(select(func.count()).select_from(org_atividades)).scalar(), 1)
        with self.assertRaisesRegex(ValueError, "já cancelada"):
            cancelar_atividade(atividade, QUALIDADE, motivo="Outra vez")

    def test_week_header(self):
        self.assertEqual(definir_semana(
            2026, 51, QUALIDADE, responsavel=" Suzana  Hora ", area="Fluxo 4",
            objetivo="Liberação do MY27.5"), 3)
        semana = carregar_semana(LEITOR, 2026, 51)
        self.assertEqual((semana["responsavel"], semana["area"]), ("Suzana Hora", "Fluxo 4"))
        self.assertEqual(semana["inicio"], date(2026, 12, 14))

    def test_journey_per_day_and_inactive_person(self):
        self.assertEqual(atualizar_pessoa(
            self.g, QUALIDADE, motivo="Meio período na sexta", jornada=[8, 8, 8, 8, 4]), 1)
        criar_atividade(2026, 51, 5, "Reunião", 5, [self.g], QUALIDADE)
        atualizar_pessoa(self.g, QUALIDADE, motivo="Mudou de setor", ativo=False)
        carga = carregar_semana(LEITOR, 2026, 51)["carga"]
        sexta = carga[(carga["sigla"] == "G") & (carga["dia"] == 5)].iloc[0]
        self.assertEqual((sexta["jornada"], sexta["nivel"]), (4.0, NIVEL_SOBRECARGA))
        # Sem atividade na semana, quem saiu não aparece mais.
        self.assertEqual(set(carregar_semana(LEITOR, 2026, 52)["carga"]["sigla"]), {"N"})
        with self.assertRaisesRegex(ValueError, "pessoas ativas"):
            criar_atividade(2026, 52, 1, "Nova", 1, [self.g], QUALIDADE)

    def test_copy_previous_week_across_year(self):
        criar_atividade(2026, 53, 1, "Dupla", 2, [self.n, self.g], QUALIDADE)
        criar_atividade(2026, 53, 2, "Só da Giovana", 1, [self.g], QUALIDADE)
        cancelada = criar_atividade(2026, 53, 3, "Cancelada", 1, [self.n], QUALIDADE)
        cancelar_atividade(cancelada, QUALIDADE, motivo="Não será feita")
        atualizar_pessoa(self.g, QUALIDADE, motivo="Mudou de setor", ativo=False)
        self.assertEqual(copiar_semana_anterior(2027, 1, QUALIDADE), 1)
        copiadas = carregar_semana(LEITOR, 2027, 1)["atividades"]
        self.assertEqual([(a["descricao"], a["pessoas"]) for a in copiadas],
                         [("Dupla", [self.n])])
        with self.assertRaisesRegex(ValueError, "já tem atividades"):
            copiar_semana_anterior(2027, 1, QUALIDADE)
        with self.assertRaisesRegex(ValueError, "não tem atividades"):
            copiar_semana_anterior(2027, 10, QUALIDADE)

    def test_actual_hours_rules(self):
        atividade = criar_atividade(2026, 51, 1, "Dimensional", 3, [self.n, self.g], QUALIDADE)

        def lancar(horas, motivo="", acao="", pessoa=None, usuario=QUALIDADE):
            return registrar_realizados([{
                "atividade_id": atividade, "pessoa_id": pessoa or self.n, "horas": horas,
                "motivo": motivo, "acao": acao}], usuario)

        for mensagem, argumentos in (
            ("Nickolas, segunda, “Dimensional”: informe o motivo", (3.5,)),
            ("informe o motivo", (0,)), ("informe as horas", (None, "Só motivo")),
            ("horas realizadas", (25, "Motivo")),
        ):
            with self.subTest(argumentos=argumentos), self.assertRaisesRegex(ValueError, mensagem):
                lancar(*argumentos)
        with self.assertRaises(PermissionError):
            lancar(3, usuario=LEITOR)
        self.assertEqual(lancar("4,5", "Peça chegou atrasada", "Cobrar fornecedor"), 1)
        self.assertEqual(lancar(4.5, "Peça chegou atrasada", "Cobrar fornecedor"), 0)
        self.assertEqual(lancar(2, pessoa=self.g), 1)  # terminou antes: sem motivo
        realizado = carregar_semana(LEITOR, 2026, 51)["atividades"][0]["realizado"]
        self.assertEqual(realizado[self.n], {"horas": 4.5, "motivo": "Peça chegou atrasada",
                                             "acao": "Cobrar fornecedor"})
        self.assertEqual(realizado[self.g]["horas"], 2.0)
        self.assertEqual(len(self._auditorias(auditoria.c.tipo_alteracao == "REALIZADO")), 4)

        # Com hora lançada, o plano não apaga a pessoa nem a atividade.
        with self.assertRaisesRegex(ValueError, "horas realizadas"):
            cancelar_atividade(atividade, QUALIDADE, motivo="Não será feita")
        with self.assertRaisesRegex(ValueError, "horas realizadas"):
            atualizar_atividade(atividade, QUALIDADE, motivo="Troca de pessoa", pessoas=[self.n])
        lancar(None, pessoa=self.g)
        self.assertEqual(atualizar_atividade(
            atividade, QUALIDADE, motivo="Troca de pessoa", pessoas=[self.n]), 1)

    def test_actual_hours_are_all_or_nothing(self):
        a = criar_atividade(2026, 51, 1, "A", 3, [self.n], QUALIDADE)
        b = criar_atividade(2026, 51, 2, "B", 3, [self.n], QUALIDADE)
        with self.assertRaisesRegex(ValueError, "motivo do desvio"):
            registrar_realizados([
                {"atividade_id": a, "pessoa_id": self.n, "horas": 3},
                {"atividade_id": b, "pessoa_id": self.n, "horas": 9}], QUALIDADE)
        self.assertEqual([x["realizado"] for x in carregar_semana(LEITOR, 2026, 51)["atividades"]],
                         [{}, {}])

    def test_history_includes_empty_weeks(self):
        self._semana_51()
        historico = historico_carga(LEITOR, 2026, 52, 3)
        nickolas = historico[historico["nome"] == "Nickolas"]
        self.assertEqual(nickolas["semana"].tolist(), [50, 51, 52])
        self.assertEqual(nickolas["horas"].tolist(), [0.0, 18.3, 0.0])
        self.assertEqual(nickolas["dias_sobrecarga"].tolist(), [0, 1, 0])
        self.assertAlmostEqual(nickolas["ocupacao"].iloc[1], 18.3 / 40)


if __name__ == "__main__":
    unittest.main()
