from datetime import date
from io import BytesIO
import unittest
from unittest.mock import patch

import openpyxl
from openpyxl.comments import Comment
from sqlalchemy import text
from streamlit.testing.v1 import AppTest

from core.auth import aprovar_solicitacao, criar_usuario
from core.custos import SECAO_DPE, SECAO_IMPORTAR
from core.custos_formulario import gerar_formulario
from core.pdf_batch import ArquivoCertificado as Arquivo
from database.cnq_import import (
    ano_do_arquivo,
    executar_importacao,
    planejar_importacao,
    referencia_do_texto,
)
from database.cnq_store import (
    atualizar_lancamento,
    cancelar_lancamento,
    encerrar_dpes,
    listar_lancamentos,
    reabrir_dpe,
    registrar_etapa,
)
from database.engine import _inicializar_esquema_para_url, engine_para_url, inicializar_esquema
from database.master_data import atualizar_registro, criar_registro, listar_registros
from tests.test_cnq_store import ADMIN, LEITOR, MOTIVO, QUALIDADE, BancoTests

NOME = "Custos da não Qualidade Cliente 2026.xlsx"
# Entidade, centro, cliente, valor, mês, empresa, tipo, descrição, contrato, observação.
LINHAS = [
    ("PO10", "1038", "VW", 1961.64, "JANEIRO", "CLIENTE", "CUSTOMER CHARGE BACK",
     "KPM 10628765 -  BCM fora do dimensional", "SIM", "KPM ABERTO EM OUTUBRO"),
    ("P010", "1387", "GM", 14052.8, "JANEIRO", "QS GM SCS", "CONTENÇÃO EXTERNA",
     "Body Montana - Ramal antena", "SIM", "/"),
    ("PO10", "1038", "GM", 3000, "MARÇO", "CLIENTE", "GARANTIA",
     "Item de garantia - Nº 1800474155", "SIM", "Parcela final"),
    ("PO10", "1038", "VW", 3117.06, "OUTUBRO", "CLIENTE", "CUSTOMER CHARGE BACK",
     "KPM 11050112 - Terminal aberto", "SIM", "KPM 11050124"),
]


def planilha(linhas=LINHAS, comentario_na=None, etapa_na=None):
    livro = openpyxl.Workbook()
    aba = livro.active
    aba["B2"] = "FORMULÁRIO REGIME DE COMPETÊNCIA"
    for letra, titulo in zip("BCDEGHIKMNOPQRS", (
            "Ent", "Conta", "Sub Conta", "C. Custo", "REF", "Projeto", "Valor", "Período Serviço",
            "EMPRESA", "CUSTO COM", "DESCRIÇÃO", "Contrato", "Observações",
            "Recebimento do Relatorio do Fornecedor", "Emissão de DPE")):
        aba[f"{letra}6"] = titulo
    for numero, (ent, centro, cliente, valor, mes, empresa, tipo, descricao, contrato, obs) in (
            enumerate(linhas, 7)):
        for letra, conteudo in zip("BCDEGHIKMNOPQ", (
                ent, "7000", "07221", centro, centro, cliente, valor, mes, empresa, tipo,
                descricao, contrato, obs)):
            aba[f"{letra}{numero}"] = conteudo
    if comentario_na:
        aba[f"I{comentario_na}"].comment = Comment(
            "[Comentário encadeado]\nSua versão…\nComentário:\n    Pagar em maio", "x")
    if etapa_na:
        aba[f"R{etapa_na}"] = date(2026, 2, 1)
    aba[f"G{len(linhas) + 9}"] = "=SUM(I7:I8)"  # total do rodapé: não é lançamento
    saida = BytesIO()
    livro.save(saida)
    return saida.getvalue()


def _tela(email, perfil):
    from core.custos import render_custos

    render_custos({"email": email, "perfil": perfil, "nome": "Teste"})


class LeituraTests(unittest.TestCase):
    def test_year_and_reference_from_text(self):
        self.assertEqual([ano_do_arquivo(n, 1999) for n in (NOME, "custos.xlsx", "x120269.xlsx")],
                         [2026, 1999, 1999])
        for descricao, observacao, esperado in (
            ("KPM11005497 - CABO SOLTO", "", "KPM 11005497"),
            ("Terminal solto HSB", "KPM11005497", "KPM 11005497"),
            ("KPM 11050112 - Terminal", "KPM 11050124", "KPM 11050112"),
            ("Nota de Débito: B 0500 0190760", "DUNS-Nº: 901334552", "B 0500 0190760"),
            ("Garantia GM 1800446269, fator 10%", "", "1800446269"),
            ("ENFITAMENTO ROOF", "RECLAMAÇÃO FORMAL SPPS 268419", "SPPS 268419"),
            ("Splice errada", "", ""),
        ):
            with self.subTest(descricao=descricao):
                self.assertEqual(referencia_do_texto(descricao, observacao), esperado)


class ImportacaoTests(BancoTests):
    def setUp(self):
        super().setUp()
        for nome, email, perfil in (("Qualidade", QUALIDADE, "QUALIDADE"),
                                    ("Leitor", LEITOR, "LEITOR")):
            aprovar_solicitacao(criar_usuario(nome, email, "SenhaSegura!456"), ADMIN, perfil)
        for codigo, centro in (("VW", "1038"), ("GM", "1387")):
            criar_registro("clientes", {"codigo": codigo, "descricao": codigo,
                                        "centro_custo": centro}, ADMIN)

    def tearDown(self):
        super().tearDown()
        engine_para_url.cache_clear()

    def _plano(self, conteudo=None, ano=2026):
        return planejar_importacao(conteudo or planilha(), NOME, QUALIDADE, ano)

    def _importar(self, conteudo=None):
        plano = self._plano(conteudo)
        return executar_importacao(plano, [i["linha"] for i in plano.itens], QUALIDADE)

    def test_import_keeps_values_and_flags_divergences(self):
        plano = self._plano(planilha(comentario_na=8))
        self.assertEqual((len(plano.itens), plano.pendencias, round(plano.total_planilha, 2)),
                         (4, [], 22131.5))
        executar_importacao(plano, [7, 8, 9, 10], QUALIDADE)
        bcm, body, garantia, terminal = listar_lancamentos(LEITOR)
        self.assertEqual((bcm["ent"], bcm["referencia"], bcm["empresa"], bcm["pendencia"]),
                         ("P010", "KPM 10628765", "CLIENTE", ""))
        self.assertEqual((body["empresa"], body["valor"], body["observacao"]),
                         ("QS GM SCS", 14052.8, "Comentário: Pagar em maio"))
        self.assertEqual((garantia["centro_custo"], garantia["ref"]), ("1038", "1038"))
        self.assertIn("GM com centro de custo 1038", garantia["pendencia"])
        self.assertIn("KPM diferente", terminal["pendencia"])

    def test_resending_only_brings_new_rows(self):
        self.assertEqual(self._importar(), 4)
        linhas = listar_lancamentos(LEITOR)
        # Editado e cancelado no sistema continuam reconhecidos como já lançados.
        atualizar_lancamento(linhas[0]["id"], {"valor": 1, "descricao": "Outro texto"}, QUALIDADE,
                             motivo=MOTIVO)
        cancelar_lancamento(linhas[1]["id"], QUALIDADE, motivo=MOTIVO)
        nova = ("P010", "1038", "VW", 812, "DEZEMBRO", "RBW", "CONTENÇÃO EXTERNA", "Malha ABS",
                "SIM", None)
        plano = self._plano(planilha([*LINHAS, nova]))
        self.assertEqual((plano.ja_lancados, [i["linha"] for i in plano.itens]), (4, [11]))
        with self.assertRaisesRegex(ValueError, "pelo menos uma linha"):
            executar_importacao(plano, [], QUALIDADE)
        executar_importacao(plano, [11], QUALIDADE)
        with self.assertRaisesRegex(ValueError, "já foi lançada"):
            executar_importacao(plano, [11], QUALIDADE)
        self.assertEqual(self._plano(ano=2027).ja_lancados, 0)  # outro ano é outro lançamento

    def test_value_fixed_in_sheet_comes_unchecked(self):
        self._importar()
        corrigida = [LINHAS[0], (*LINHAS[1][:3], 14000, *LINHAS[1][4:]), *LINHAS[2:]]
        plano = self._plano(planilha(corrigida))
        self.assertEqual(plano.tabela()["Importar"].tolist(), [False])
        self.assertIn("Parecido com o custo nº 2", plano.itens[0]["aviso"])

    def test_bad_rows_do_not_enter(self):
        base = LINHAS[1]

        def com(indice, valor):
            return (*base[:indice], valor, *base[indice + 1:])

        ruins = [com(2, "FIAT"), com(3, None), com(4, "SMARCH"), com(5, "XPTO"),
                 com(6, "FRETE"), com(6, "GARANTIA"), com(7, None), com(5, None)]
        plano = self._plano(planilha([base, *ruins, base], etapa_na=7))
        self.assertEqual(len(plano.itens), 1)
        problemas = [p["Problema"] for p in plano.pendencias]
        for trecho, problema in zip((
            "FIAT", "Valor", "SMARCH", "XPTO", "Custo com", "débitos do cliente", "Descrição",
            "empresa em branco", "igual à linha 7", "etapas não são importadas",
        ), problemas, strict=True):
            self.assertIn(trecho, problema)
        with self.assertRaisesRegex(ValueError, "xlsx"):
            planejar_importacao(b"x", "a.csv", QUALIDADE, 2026)
        with self.assertRaises(PermissionError):
            planejar_importacao(planilha(), NOME, LEITOR, 2026)

    def test_contract_that_differs_from_the_list_is_flagged(self):
        rbw = next(r for r in listar_registros("terceiros", ADMIN) if r["codigo"] == "QS GM SCS")
        atualizar_registro("terceiros", rbw["id"], {"autorizado": False}, ADMIN, motivo=MOTIVO)
        self._importar()
        linha = listar_lancamentos(LEITOR)[1]
        self.assertFalse(linha["contrato"])
        self.assertIn("Contrato = SIM", linha["pendencia"])

    def test_failure_rolls_everything_back(self):
        plano = self._plano()
        plano.itens[-1]["dados"]["cliente_id"] = 999
        with self.assertRaisesRegex(ValueError, "Linha 10: Cliente"):
            executar_importacao(plano, [7, 10], QUALIDADE)
        self.assertEqual(listar_lancamentos(LEITOR), [])

    def test_form_round_trip(self):
        self._importar()
        linhas = listar_lancamentos(LEITOR)
        registrar_etapa(linhas[1]["id"], 1, date(2026, 2, 3), "Felipe", QUALIDADE)
        atualizar_lancamento(linhas[0]["id"], {"observacao": "=1+1"}, QUALIDADE, motivo=MOTIVO)
        arquivo = gerar_formulario(listar_lancamentos(LEITOR), "Teste")
        aba = openpyxl.load_workbook(BytesIO(arquivo)).active
        self.assertEqual([aba[c].value for c in ("C4", "B7", "H8", "I8", "K8", "M8", "R8", "I12")],
                         ["Teste", "P010", "GM", 14052.8, "JANEIRO", "QS GM SCS",
                          "03/02/2026 - Felipe", "=SUM(I7:I10)"])
        self.assertEqual((aba["Q7"].value, aba["Q7"].data_type), ("=1+1", "s"))
        plano = self._plano(arquivo)
        self.assertEqual((plano.ja_lancados, plano.itens), (4, []))
        gerar_formulario([], "Teste")  # sem linhas também não quebra

    def test_closing_old_dpes(self):
        self._importar()
        chargeback, body = (x["id"] for x in listar_lancamentos(LEITOR)[:2])
        with self.assertRaisesRegex(ValueError, "não tem DPE em andamento"):
            encerrar_dpes([body, chargeback], QUALIDADE, motivo=MOTIVO)
        self.assertEqual(listar_lancamentos(LEITOR)[1]["proxima_etapa"], 1)  # tudo ou nada
        self.assertEqual(encerrar_dpes([body, body], QUALIDADE, motivo=MOTIVO), 1)
        linha = listar_lancamentos(LEITOR)[1]
        self.assertEqual((linha["proxima_etapa"], linha["dpe_encerrada"]), (None, MOTIVO))
        with self.assertRaisesRegex(ValueError, "reabra"):
            registrar_etapa(body, 1, date(2026, 2, 3), "Felipe", QUALIDADE)
        with self.assertRaises(PermissionError):
            reabrir_dpe(body, LEITOR, motivo=MOTIVO)
        reabrir_dpe(body, QUALIDADE, motivo=MOTIVO)
        self.assertEqual(listar_lancamentos(LEITOR)[1]["proxima_etapa"], 1)
        with self.assertRaisesRegex(ValueError, "não está encerrada"):
            reabrir_dpe(body, QUALIDADE, motivo=MOTIVO)

    def test_migration_adds_columns_to_c1_database(self):
        self._importar()
        with engine_para_url(self.database_url).begin() as conexao:
            for comando in ("ALTER TABLE cnq_lancamentos DROP COLUMN dpe_encerrada",
                            "ALTER TABLE cnq_lancamentos DROP COLUMN chave_importacao",
                            "DELETE FROM qmax_schema_migracoes "
                            "WHERE versao = 'cnq_importacao_e_encerramento_v1'"):
                conexao.execute(text(comando))
        _inicializar_esquema_para_url.cache_clear()
        inicializar_esquema()
        self.assertEqual(len(listar_lancamentos(LEITOR)), 4)
        # Sem a chave de origem, o conteúdo ainda evita a duplicação.
        self.assertEqual(self._plano().ja_lancados, 4)

    def _app(self, email, perfil, secao):
        app = AppTest.from_function(_tela, args=(email, perfil), default_timeout=30)
        app.session_state["qmax_abas_custos"] = secao
        return self._run(app)

    def _run(self, app):
        app = app.run()
        self.assertFalse(app.exception, app.exception)
        return app

    def test_import_screen(self):
        with patch("core.custos.st.file_uploader", return_value=Arquivo(NOME, planilha())):
            app = self._app(QUALIDADE, "QUALIDADE", SECAO_IMPORTAR)
            self.assertEqual(app.number_input[0].value, 2026)
            botao = app.button(key="cnq_importar_gravar")
            self.assertEqual(botao.label, "Importar 4 lançamento(s)")
            app = self._run(botao.click())
            avisos = " ".join(s.value for s in app.success)
            self.assertIn("4 lançamento(s) importado(s)", avisos)
            self.assertIn("Nada novo", avisos)
        self.assertEqual(len(listar_lancamentos(LEITOR)), 4)
        leitor = self._app(LEITOR, "LEITOR", SECAO_IMPORTAR)
        self.assertNotIn(SECAO_IMPORTAR, leitor.session_state["qmax_abas_custos"])

    def test_close_old_dpes_through_screen(self):
        self._importar()
        app = self._app(QUALIDADE, "QUALIDADE", SECAO_DPE)
        self.assertTrue(app.button(key="cnq_enc_gravar").disabled)
        app.text_input(key="cnq_enc_motivo").input("Notas concluídas antes do sistema")
        app.checkbox(key="cnq_enc_conf").check()
        self._run(app)
        app = self._run(app.button(key="cnq_enc_gravar").click())
        self.assertIn("1 DPE(s) encerrada(s).", [s.value for s in app.success])
        self.assertIsNone(listar_lancamentos(LEITOR)[1]["proxima_etapa"])
        self.assertNotIn("cnq_enc_gravar", [b.key for b in app.button])


if __name__ == "__main__":
    unittest.main()
