import os
from datetime import date, datetime, time, timezone
from decimal import Decimal
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

from core.auth import aprovar_solicitacao, criar_usuario, provisionar_administrador
from core.master_data_management import formatar_valor, tabela_exibicao
from database.engine import (
    DATABASE_URL_SECRET,
    REQUIRE_SHARED_DATABASE_SECRET,
    engine_para_url,
    inicializar_esquema,
)
from database.master_data import (
    CADASTROS,
    criar_registro,
    desativar_registro,
    listar_registros,
    obter_registro,
)

ADMIN = "admin@example.com"
QUALIDADE = "qualidade@example.com"
LEITOR = "leitor@example.com"


def _tela(email, perfil):
    from core.master_data_management import render_cadastros_mestres

    render_cadastros_mestres({"email": email, "perfil": perfil, "nome": "Teste"})


class FormatacaoTests(unittest.TestCase):
    def test_formatar_valor(self):
        campo_ref = CADASTROS["part_numbers"].campo("projeto_id")
        self.assertEqual(formatar_valor(campo_ref, 3, {3: "POLO — Polo"}), "POLO — Polo")
        self.assertEqual(formatar_valor(campo_ref, 9, {}), "#9")
        self.assertEqual(formatar_valor(None, None, {}), "")
        self.assertEqual(formatar_valor(None, True, {}), "Sim")
        self.assertEqual(formatar_valor(None, Decimal("98.5000"), {}), "98,5")
        self.assertEqual(formatar_valor(None, Decimal("150.0000"), {}), "150")
        self.assertEqual(formatar_valor(None, date(2027, 3, 1), {}), "01/03/2027")
        self.assertEqual(formatar_valor(None, time(22, 0), {}), "22:00")
        self.assertEqual(
            formatar_valor(None, datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc), {}),
            "01/01/2026 09:00",
        )

    def test_tabela_exibicao_omits_hidden_fields_and_shows_status(self):
        cadastro = CADASTROS["part_numbers"]
        registro = {
            "codigo": "PN1", "descricao": "Chicote", "projeto_id": 1, "familia_id": 2,
            "linha_padrao_id": None, "revisao": "A", "ativo": False,
            "motivo_desativacao": "Fim de série", "atualizado_por": ADMIN,
            "atualizado_em": datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc),
        }  # sem custo_padrao: oculto para o perfil
        tabela = tabela_exibicao(
            cadastro, [registro],
            {"projetos": {1: "P1 — Projeto"}, "familias": {2: "F1 — Família"}, "linhas": {}},
            incluir_inativos=True,
        )
        self.assertNotIn("Custo padrão (R$)", tabela.columns)
        linha = tabela.iloc[0]
        self.assertEqual(linha["Part Number"], "PN1")
        self.assertEqual(linha["Projeto"], "P1 — Projeto")
        self.assertEqual(linha["Linha padrão"], "")
        self.assertEqual(linha["Situação"], "Inativo")
        self.assertEqual(linha["Motivo da desativação"], "Fim de série")


class TelaCadastrosTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.database_url = (
            "sqlite:///" + (Path(self.temp_dir.name) / "tela.db").as_posix()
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
            aprovar_solicitacao(criar_usuario(nome, email, "SenhaSegura!456"), ADMIN, perfil)
        cliente = criar_registro("clientes", {"codigo": "VW", "descricao": "Volkswagen"}, ADMIN)
        projeto = criar_registro(
            "projetos",
            {"codigo": "POLO", "descricao": "Polo", "cliente_id": cliente, "fase": "SÉRIE"},
            ADMIN,
        )
        familia = criar_registro("familias", {"codigo": "MOTOR", "descricao": "Motor"}, ADMIN)
        self.pn = criar_registro(
            "part_numbers",
            {"codigo": "PN-1", "descricao": "Chicote motor", "projeto_id": projeto,
             "familia_id": familia, "revisao": "A", "custo_padrao": "10"},
            ADMIN,
        )

    def tearDown(self):
        self.env_patch.stop()
        engine_para_url(self.database_url).dispose()
        engine_para_url.cache_clear()
        self.temp_dir.cleanup()

    def _app(self, email, perfil):
        app = AppTest.from_function(_tela, args=(email, perfil), default_timeout=30)
        app.run()
        self.assertFalse(app.exception, app.exception)
        return app

    def _botao(self, app, rotulo):
        return next(botao for botao in app.button if botao.label == rotulo)

    def test_reader_sees_list_without_cost_and_without_edit_forms(self):
        app = self._app(LEITOR, "LEITOR")
        app.selectbox(key="md_cadastro_ativo").set_value("part_numbers").run()
        self.assertFalse(app.exception, app.exception)
        tabela = app.dataframe[0].value
        self.assertEqual(tabela["Part Number"].tolist(), ["PN-1"])
        self.assertEqual(tabela["Projeto"].tolist(), ["POLO — Polo"])
        self.assertNotIn("Custo padrão (R$)", tabela.columns)
        self.assertEqual(len(app.expander), 0)
        self.assertIn("apenas consulta", " ".join(c.value for c in app.caption))

    def test_quality_creates_edits_and_deactivates_through_screen(self):
        app = self._app(QUALIDADE, "QUALIDADE")
        app.selectbox(key="md_cadastro_ativo").set_value("familias").run()
        app.text_input(key="md_novo_familias_codigo").input("painel")
        app.text_input(key="md_novo_familias_descricao").input("Chicote do painel")
        self._botao(app, "Cadastrar").click().run()
        self.assertFalse(app.exception, app.exception)
        self.assertEqual(
            [r["codigo"] for r in listar_registros("familias", ADMIN)],
            ["MOTOR", "PAINEL"],
        )
        self.assertIn("PAINEL cadastrado", app.success[0].value)

        # Edição exige motivo: sem motivo, erro de validação e nada muda.
        app.selectbox(key="md_cadastro_ativo").set_value("part_numbers").run()
        prefixo = f"md_editar_part_numbers_{self.pn}"
        app.text_input(key=f"{prefixo}_revisao").input("B")
        app.text_input(key=f"{prefixo}_custo_padrao").input("12,5")
        self._botao(app, "Salvar alterações").click().run()
        self.assertIn("motivo", app.error[0].value)
        self.assertEqual(obter_registro("part_numbers", self.pn, ADMIN)["revisao"], "A")

        app.text_input(key=f"{prefixo}_revisao").input("B")
        app.text_input(key=f"{prefixo}_custo_padrao").input("12,5")
        app.text_input(key=f"{prefixo}_motivo").input("CN 42 alterou a revisão")
        self._botao(app, "Salvar alterações").click().run()
        self.assertFalse(app.exception, app.exception)
        registro = obter_registro("part_numbers", self.pn, ADMIN)
        self.assertEqual(
            (registro["revisao"], registro["custo_padrao"]), ("B", Decimal("12.5000"))
        )
        self.assertIn("2 campo(s) atualizado(s)", app.success[0].value)

        # Desativar só libera com motivo e confirmação.
        self.assertTrue(self._botao(app, "Desativar").disabled)
        app.text_input(key="md_desativar_motivo_part_numbers").input("Fim de série")
        app.run()
        self.assertTrue(self._botao(app, "Desativar").disabled)
        app.checkbox(key=f"md_desativar_confirma_part_numbers_{self.pn}").check().run()
        self.assertFalse(self._botao(app, "Desativar").disabled)
        self._botao(app, "Desativar").click().run()
        self.assertFalse(app.exception, app.exception)
        self.assertFalse(obter_registro("part_numbers", self.pn, ADMIN)["ativo"])

    def test_blocked_deactivation_shows_business_message(self):
        app = self._app(ADMIN, "ADMIN")
        app.selectbox(key="md_cadastro_ativo").set_value("clientes").run()
        app.text_input(key="md_desativar_motivo_clientes").input("Cliente encerrado")
        cliente_id = listar_registros("clientes", ADMIN)[0]["id"]
        app.checkbox(key=f"md_desativar_confirma_clientes_{cliente_id}").check().run()
        self._botao(app, "Desativar").click().run()
        self.assertIn("1 em Projetos", app.error[0].value)
        self.assertTrue(listar_registros("clientes", ADMIN)[0]["ativo"])

    def test_search_suggests_other_register_and_keeps_term(self):
        app = self._app(LEITOR, "LEITOR")  # abre em Clientes
        app.text_input(key="md_busca").input("pn-1").run()
        self.assertIn("Nenhum registro encontrado.", [i.value for i in app.info])
        self._botao(app, "Ver em Part Numbers (1)").click().run()
        self.assertFalse(app.exception, app.exception)
        self.assertEqual(app.selectbox(key="md_cadastro_ativo").value, "part_numbers")
        self.assertEqual(app.text_input(key="md_busca").value, "pn-1")
        self.assertEqual(app.dataframe[0].value["Part Number"].tolist(), ["PN-1"])

    def test_hr_sync_section_only_on_collaborators_for_quality(self):
        rotulo = "🔄 Sincronizar com a exportação do RH"
        app = self._app(QUALIDADE, "QUALIDADE")
        self.assertNotIn(rotulo, [e.label for e in app.expander])
        app.selectbox(key="md_cadastro_ativo").set_value("colaboradores").run()
        self.assertFalse(app.exception, app.exception)
        self.assertIn(rotulo, [e.label for e in app.expander])
        leitor = self._app(LEITOR, "LEITOR")
        leitor.selectbox(key="md_cadastro_ativo").set_value("colaboradores").run()
        self.assertNotIn(rotulo, [e.label for e in leitor.expander])

    def test_initial_load_section_is_admin_only(self):
        rotulo = "📥 Carga inicial por planilha (somente ADMIN)"
        self.assertIn(rotulo, [e.label for e in self._app(ADMIN, "ADMIN").expander])
        self.assertNotIn(
            rotulo, [e.label for e in self._app(QUALIDADE, "QUALIDADE").expander]
        )

    def test_new_record_form_waits_for_required_parent(self):
        # Sem nenhum cliente ativo, não há como cadastrar projetos.
        for chave, codigo, motivo in (
            ("part_numbers", "PN-1", "Fim de série"),
            ("projetos", "POLO", "Projeto encerrado"),
            ("clientes", "VW", "Cliente encerrado"),
        ):
            registro = next(r for r in listar_registros(chave, ADMIN) if r["codigo"] == codigo)
            desativar_registro(chave, registro["id"], ADMIN, motivo=motivo)
        app = self._app(ADMIN, "ADMIN")
        app.selectbox(key="md_cadastro_ativo").set_value("projetos").run()
        self.assertIn("Clientes", " ".join(info.value for info in app.info))


if __name__ == "__main__":
    unittest.main()
