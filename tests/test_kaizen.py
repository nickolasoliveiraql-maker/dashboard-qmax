from datetime import date, timedelta
import hashlib
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

from core.auth import aprovar_solicitacao, criar_usuario, provisionar_administrador
from database.audit_store import auditoria
from database.colaboradores_sync import executar_sincronizacao, planejar_sincronizacao
from database.engine import (
    DATABASE_URL_SECRET,
    REQUIRE_SHARED_DATABASE_SECRET,
    engine_para_url,
    inicializar_esquema,
    obter_engine,
)
from database.kaizen_store import (
    CANCELADO,
    ETAPA_ANDAMENTO,
    ETAPA_CONCLUIDO,
    ETAPA_IDEIA,
    atualizar_kaizen,
    calcular_resultado,
    cancelar_kaizen,
    carregar_kaizen,
    criar_kaizen,
    definir_meta,
    incluir_participantes,
    mudar_etapa,
    retirar_participante,
)
from database.master_data import listar_registros
from tests.test_colaboradores_sync import exportacao, pessoa

ADMIN = "admin@example.com"
QUALIDADE = "qualidade@example.com"
LEITOR = "leitor@example.com"
MOTIVO = "Ajuste combinado"
HOJE = date.today()


def _tela(email, perfil):
    from core.kaizen import tela_kaizen

    tela_kaizen({"email": email, "perfil": perfil, "nome": "Teste"})


def _chave_tabela(numero, etapa):
    assinatura = hashlib.sha1(f"{numero}{etapa}".encode()).hexdigest()[:12]
    return f"kz_tabela_{assinatura}"


class KaizenTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.database_url = "sqlite:///" + (Path(self.temp_dir.name) / "kz.db").as_posix()
        self.env_patch = patch.dict(os.environ, {
            DATABASE_URL_SECRET: self.database_url, REQUIRE_SHARED_DATABASE_SECRET: "false"})
        self.env_patch.start()
        inicializar_esquema()
        provisionar_administrador("Admin", ADMIN, "SenhaSegura!123")
        for nome, email, perfil in (("Qualidade", QUALIDADE, "QUALIDADE"),
                                    ("Leitor", LEITOR, "LEITOR")):
            aprovar_solicitacao(criar_usuario(nome, email, "SenhaSegura!456"), ADMIN, perfil)
        executar_sincronizacao(planejar_sincronizacao(exportacao([
            pessoa(100, "Ana"), pessoa(200, "Bruno"), pessoa(300, "Carla"),
        ]), "rh.xlsx", ADMIN), ADMIN)
        self.p = {r["codigo"]: r["id"] for r in listar_registros("colaboradores", ADMIN)}
        incluir_participantes([self.p["100"], self.p["200"]], QUALIDADE)

    def tearDown(self):
        self.env_patch.stop()
        engine_para_url(self.database_url).dispose()
        engine_para_url.cache_clear()
        self.temp_dir.cleanup()

    def criar(self, quem="100", etapa=ETAPA_CONCLUIDO, data=HOJE, **extra):
        return criar_kaizen({
            "colaborador_id": self.p[quem], "etapa": etapa, "data": data,
            "titulo": "Gabarito de fita", "area": "Linha 1",
            "resultado": "Tempo menor" if etapa == ETAPA_CONCLUIDO else "", **extra}, QUALIDADE)

    def resultado(self, ano=HOJE.year, hoje=HOJE):
        return calcular_resultado(carregar_kaizen(LEITOR), ano, hoje)

    def linha(self, numero):
        return carregar_kaizen(LEITOR)["kaizens"].set_index("Nº").loc[numero]

    def test_only_completed_count_against_yearly_goal(self):
        self.criar()
        self.criar(data=date(HOJE.year - 1, 6, 1))
        self.criar(etapa=ETAPA_ANDAMENTO)
        self.criar("200", ETAPA_IDEIA)
        cancelar_kaizen(self.criar("200"), QUALIDADE, motivo=MOTIVO)
        r = self.resultado()
        self.assertEqual((r["meta_total"], r["concluidos"], r["andamento"], r["ideias"]),
                         (24, 1, 1, 1))
        self.assertEqual(r["pessoas"].set_index("Pessoa")["Concluídos"].to_dict(),
                         {"Ana": 1, "Bruno": 0})
        self.assertEqual(r["mensal"][HOJE.month - 1], 1)
        self.assertEqual(self.resultado(HOJE.year - 1)["mensal"][5], 1)

    def test_expected_pace(self):
        self.assertEqual(self.resultado(2026, date(2026, 7, 2))["esperado"], 12)
        self.assertEqual(self.resultado(2026, date(2027, 3, 1))["esperado"], 24)
        self.assertEqual(self.resultado(2027, date(2026, 7, 2))["esperado"], 0)

    def test_who_leaves_stops_counting_but_history_stays(self):
        self.criar("200")
        retirar_participante(self.p["200"], QUALIDADE, motivo="Saiu da empresa")
        r = self.resultado()
        self.assertEqual((r["meta_total"], r["concluidos"], r["fora"]), (12, 0, 1))
        with self.assertRaisesRegex(ValueError, "lista de participantes"):
            self.criar("200")
        with self.assertRaisesRegex(ValueError, "lista de participantes"):
            self.criar("300")
        self.assertEqual(incluir_participantes([self.p["100"], self.p["200"]], QUALIDADE), 1)
        self.assertEqual(self.resultado()["concluidos"], 1)

    def test_goal_is_editable_per_year(self):
        definir_meta(HOJE.year, 10, QUALIDADE, motivo=MOTIVO)
        self.assertEqual(self.resultado()["meta_total"], 20)
        self.assertEqual(self.resultado(HOJE.year + 1)["meta_total"], 24)
        for invalida in (0, "x", None):
            with self.assertRaises(ValueError):
                definir_meta(HOJE.year, invalida, QUALIDADE, motivo=MOTIVO)

    def test_stages_forward_and_back(self):
        ontem = HOJE - timedelta(days=1)
        numero = self.criar(etapa=ETAPA_IDEIA, data=ontem)
        with self.assertRaisesRegex(ValueError, "anterior"):
            mudar_etapa(numero, ETAPA_ANDAMENTO, QUALIDADE, quando=ontem - timedelta(days=1))
        mudar_etapa(numero, ETAPA_ANDAMENTO, QUALIDADE, quando=ontem)
        with self.assertRaisesRegex(ValueError, "resultado"):
            mudar_etapa(numero, ETAPA_CONCLUIDO, QUALIDADE)
        mudar_etapa(numero, ETAPA_CONCLUIDO, QUALIDADE, resultado="Menos retrabalho")
        linha = self.linha(numero)
        self.assertEqual((linha["Ideia em"], linha["Iniciado em"], linha["Concluído em"]),
                         (ontem, ontem, HOJE))
        with self.assertRaisesRegex(ValueError, "motivo"):
            mudar_etapa(numero, ETAPA_ANDAMENTO, QUALIDADE)
        mudar_etapa(numero, ETAPA_ANDAMENTO, QUALIDADE, motivo="Concluído por engano")
        self.assertIsNone(self.linha(numero)["Concluído em"])
        self.assertEqual(self.resultado()["concluidos"], 0)

    def test_validation_audit_and_permissions(self):
        with self.assertRaisesRegex(ValueError, "resultado"):
            self.criar(resultado="")
        with self.assertRaisesRegex(ValueError, "futura"):
            self.criar(data=HOJE + timedelta(days=1))
        with self.assertRaisesRegex(ValueError, "título"):
            self.criar(titulo=" ")
        numero = self.criar()
        self.assertEqual(atualizar_kaizen(numero, {"titulo": "Gabarito novo"}, QUALIDADE,
                                          motivo=MOTIVO), 1)
        with self.assertRaisesRegex(ValueError, "resultado"):
            atualizar_kaizen(numero, {"resultado": ""}, QUALIDADE, motivo=MOTIVO)
        cancelar_kaizen(numero, QUALIDADE, motivo="Lançado em duplicidade")
        self.assertEqual(self.linha(numero)["Etapa"], CANCELADO)
        with self.assertRaisesRegex(ValueError, "cancelado"):
            atualizar_kaizen(numero, {"titulo": "Outro título"}, QUALIDADE, motivo=MOTIVO)
        with obter_engine().connect() as conexao:
            tipos = {linha.tipo_alteracao for linha in conexao.execute(
                auditoria.select().where(auditoria.c.entidade_id == f"KZ-{numero}"))}
        self.assertEqual(tipos, {"CRIAÇÃO", "EDIÇÃO", "CANCELAMENTO"})
        for acao in (
            lambda: incluir_participantes([self.p["300"]], LEITOR),
            lambda: definir_meta(HOJE.year, 5, LEITOR, motivo=MOTIVO),
            lambda: retirar_participante(self.p["100"], LEITOR, motivo=MOTIVO),
            lambda: cancelar_kaizen(numero, LEITOR, motivo=MOTIVO),
        ):
            with self.assertRaises(PermissionError):
                acao()

    def _app(self, email=QUALIDADE, perfil="QUALIDADE", aba=None):
        app = AppTest.from_function(_tela, args=(email, perfil), default_timeout=30)
        if aba:
            app.session_state["qmax_abas_kaizen"] = aba
        app.run()
        self.assertFalse(app.exception, app.exception)
        return app

    def test_result_screen(self):
        self.criar()
        app = self._app()
        self.assertIn("12 por pessoa × 2", " ".join(m.value for m in app.markdown))
        self.assertEqual(len(app.expander), 2)
        self.assertEqual(len(self._app(LEITOR, "LEITOR").expander), 0)

    def test_empty_list_guides_the_user(self):
        for quem in ("100", "200"):
            retirar_participante(self.p[quem], QUALIDADE, motivo=MOTIVO)
        self.assertIn("Inclua a equipe", self._app().info[0].value)
        self.assertIn("Nenhum Kaizen", self._app(LEITOR, "LEITOR", "💡 Kaizens").info[0].value)

    def test_create_and_finish_on_screen(self):
        app = self._app(aba="💡 Kaizens")
        app.selectbox[0].set_value(self.p["100"])
        next(t for t in app.text_input if t.label == "Título *").set_value("Suporte do scanner")
        next(t for t in app.text_input if t.label == "Área *").set_value("Linha 2")
        next(b for b in app.button if b.label == "Lançar Kaizen").click().run()
        self.assertFalse(app.exception, app.exception)
        self.assertIn("nº 1 lançado", app.success[0].value)
        chave = _chave_tabela(1, ETAPA_IDEIA)
        app.session_state[chave] = {"selection": {"rows": [0], "columns": [], "cells": []}}
        app.run()
        app.selectbox(key=f"kz_av_1_{ETAPA_IDEIA}").set_value(ETAPA_CONCLUIDO).run()
        self.assertTrue(app.button(key="kz_av_btn_1").disabled)
        app.text_area(key="kz_av_res_1").set_value("Leitura mais rápida").run()
        app.button(key="kz_av_btn_1").click().run()
        self.assertFalse(app.exception, app.exception)
        self.assertEqual(self.resultado()["concluidos"], 1)

    def test_reader_sees_details_without_actions(self):
        self.criar()
        app = self._app(LEITOR, "LEITOR", "💡 Kaizens")
        self.assertEqual(len(app.expander), 0)
        chave = _chave_tabela(1, ETAPA_CONCLUIDO)
        app.session_state[chave] = {"selection": {"rows": [0], "columns": [], "cells": []}}
        app.run()
        self.assertIn("Kaizen nº 1", " ".join(m.value for m in app.markdown))
        self.assertEqual(len(app.tabs), 0)


if __name__ == "__main__":
    unittest.main()
