import os
from datetime import date, datetime, time, timedelta
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import patch

import openpyxl
import pandas as pd
from streamlit.testing.v1 import AppTest

from core.auth import aprovar_solicitacao, criar_usuario, provisionar_administrador
from core.ftq_analise import (
    CLASSE_PROCESSO,
    CLASSE_TREINAMENTO,
    pares_invertidos,
    processo_operador,
    surtos,
    tempo_deteccao,
)
from database.colaboradores_sync import executar_sincronizacao, planejar_sincronizacao
from database.engine import (
    DATABASE_URL_SECRET,
    REQUIRE_SHARED_DATABASE_SECRET,
    engine_para_url,
    inicializar_esquema,
)
from database.ftq_store import (
    candidatos_operador,
    carregar_registros,
    casar_pessoa,
    criar_defeito,
    executar_importacao,
    pendencias_agrupadas,
    planejar_importacao,
    registrar_alias,
    separar_cavidade,
    turno_do_horario,
)
from database.master_data import criar_registro, listar_registros
from tests.test_colaboradores_sync import exportacao, pessoa

ADMIN = "admin@example.com"
QUALIDADE = "qualidade@example.com"
LEITOR = "leitor@example.com"
BASE = datetime.combine(date.today() - timedelta(days=3), time(0, 0))


def _tela(email, perfil):
    from core.ftq import render_ftq

    render_ftq({"email": email, "perfil": perfil, "nome": "Teste"})


CABECALHO = ["JIT", "LINHA", "POSTO", "PN CLIENTE", "LANÇAMENTO FTQ", "LOCAL", "DEFEITO",
             "CONECTOR", "CAV. 1", "CAV. 2", "QUEM REGISTROU", "QUEM ERROU", "TURNO",
             "OCORRIDO"]


def linha(jit, *, linha_="GEM BODY", posto="L_POSTO_09", defeito="CAVIDADE ERRADA",
          deteccao=BASE + timedelta(hours=9), ocorrido=None, errou="MICHELLE PEREIRA",
          turno="1", cav1="13-746,A,", cav2="-", conector="A15_X5"):
    return [jit, linha_, posto, "52203342", deteccao.strftime("%d/%m/%Y %H:%M"), "FTQ - ROB",
            defeito, conector, cav1, cav2, "SIMONE SANTOS", errou, turno,
            ocorrido.strftime("%d/%m/%Y %H:%M") if ocorrido else None]


def planilha(linhas) -> bytes:
    livro = openpyxl.Workbook()
    livro.active.append(CABECALHO)
    for item in linhas:
        livro.active.append(item)
    saida = BytesIO()
    livro.save(saida)
    return saida.getvalue()


LINHAS = [
    linha(1, ocorrido=BASE + timedelta(hours=8)),
    linha(1, ocorrido=BASE + timedelta(hours=8)),  # duplicada (mesma chave)
    linha(2, posto="-", errou=None, turno="0", deteccao=BASE + timedelta(hours=20)),
    linha(3, defeito="TERMINAL DESLIGADO", errou="JOSEANE SILVA", turno="2",
          deteccao=BASE + timedelta(hours=16), ocorrido=BASE + timedelta(hours=17)),
    linha(4, linha_="ALGO DESCONHECIDO", defeito="CIRCUITO INVERTIDO",
          cav1="35-745,,", cav2="14-745,,"),
]


class RegrasPurasTests(unittest.TestCase):
    def test_cavity_parsing(self):
        self.assertEqual(separar_cavidade("13-746,A,"), ("13", "746A"))
        self.assertEqual(separar_cavidade("35-745,,"), ("35", "745"))
        self.assertEqual(separar_cavidade("42-6030,B,/6030,C,"), ("42", "6030B/6030C"))
        self.assertEqual(separar_cavidade("-"), ("", ""))

    def test_file_diagnosis(self):
        from database.ftq_store import diagnosticar_arquivo

        self.assertIsNone(diagnosticar_arquivo(planilha([])))
        protegido = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 100 + \
            "EncryptedPackage".encode("utf-16-le")
        self.assertIn("protegido", diagnosticar_arquivo(protegido))
        self.assertIn(".xls", diagnosticar_arquivo(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 50))
        self.assertIn("HTML", diagnosticar_arquivo(b"<html><table><tr><td>JIT"))
        self.assertIn("CSV", diagnosticar_arquivo("JIT;LINHA;POSTO\n1;GEM;P1".encode()))

    def test_reads_export_with_empty_fill_style(self):
        """Manifesto do FTQ Online: ``<fill/>`` no styles.xml (o openpyxl recusa)."""
        import zipfile

        from core.dashboard_imports import reparar_estilos_xlsx
        from database.ftq_store import ler_exportacao

        original = planilha(LINHAS)
        entrada, saida = zipfile.ZipFile(BytesIO(original)), BytesIO()
        with zipfile.ZipFile(saida, "w") as destino:
            for item in entrada.infolist():
                dados = entrada.read(item)
                if item.filename == "xl/styles.xml":
                    dados = dados.replace(b"</fills>", b"<fill/></fills>", 1)
                destino.writestr(item, dados)
        quebrado = saida.getvalue()
        with self.assertRaises(TypeError):
            pd.ExcelFile(BytesIO(quebrado))
        self.assertIsNone(reparar_estilos_xlsx(original))
        lidas, esperadas = ler_exportacao(quebrado), ler_exportacao(original)
        self.assertEqual(len(lidas), len(LINHAS))
        self.assertEqual(lidas, esperadas)  # mesmos valores, inclusive datas

    def test_shift_from_time_including_overnight(self):
        turnos = [SimpleNamespace(id=1, hora_inicio=time(5, 30), hora_fim=time(15, 18)),
                  SimpleNamespace(id=2, hora_inicio=time(15, 18), hora_fim=time(5, 30))]
        casos = {time(5, 29): 2, time(5, 30): 1, time(15, 17): 1, time(15, 18): 2,
                 time(23, 0): 2, time(2, 0): 2}
        for hora, esperado in casos.items():
            with self.subTest(hora=hora):
                self.assertEqual(turno_do_horario(datetime.combine(date.today(), hora), turnos),
                                 esperado)
        self.assertIsNone(turno_do_horario(None, turnos))

    def test_short_name_matching(self):
        pessoas = [(1, "MICHELLE PEREIRA DA SILVA"), (2, "JOSEANE SILVA SOUZA"),
                   (3, "JOSEANE APARECIDA SILVA"), (4, "MARIA SOUZA")]
        self.assertEqual(casar_pessoa("Michelle Pereira", pessoas), 1)
        self.assertIsNone(casar_pessoa("JOSEANE SILVA", pessoas))  # ambíguo
        self.assertIsNone(casar_pessoa("MARIA", pessoas))  # só um nome
        self.assertIsNone(casar_pessoa("ANA LIMA", pessoas))

    def test_analysis(self):
        agora = datetime(2026, 11, 5, 9, 0)
        base = dict(produto="GEM BODY", posto="P1", conector="X1", defeito="CAVIDADE ERRADA",
                    turno="1º turno", cav1_numero="1", cav1_circuitos="10",
                    cav2_numero="", cav2_circuitos="", tempo_deteccao_minutos=60,
                    status_saneamento="COMPLETO", jit="J")
        dados = pd.DataFrame(
            [{**base, "id": i, "data_deteccao": agora + timedelta(minutes=i),
              "operador": f"OP{i % 4}"} for i in range(4)]
            + [{**base, "id": 10 + i, "posto": "P2", "conector": "X2",
                "data_deteccao": agora, "operador": "OP9"} for i in range(5)]
            + [{**base, "id": 20 + i, "defeito": "CIRCUITO INVERTIDO", "cav2_numero": "2",
                "cav2_circuitos": "20", "data_deteccao": agora - timedelta(days=i),
                "operador": "OPX", "tempo_deteccao_minutos": None} for i in range(2)]
        )
        tabela = surtos(dados, 3)
        self.assertEqual(sorted(tabela["Ocorrências"].tolist()), [4, 5])
        pares = pares_invertidos(dados, 2)
        self.assertEqual(pares["Inversões"].tolist(), [2])
        self.assertIn("cav 1 (10) ⇄ cav 2 (20)", pares["Par de circuitos"].iloc[0])
        hipoteses = processo_operador(dados, 4).set_index("Posto")["Hipótese"]
        self.assertEqual(hipoteses["P1"], CLASSE_PROCESSO)  # 4 operadores diferentes
        self.assertEqual(hipoteses["P2"], CLASSE_TREINAMENTO)  # 1 operador concentra
        tempos = tempo_deteccao(dados).iloc[0]
        self.assertEqual((tempos["Registros"], tempos["Com horário de montagem"], tempos["Mediana (h)"]),
                         (11, 9, 1.0))


class VisualFTQTests(unittest.TestCase):
    def test_figures(self):
        from core.ftq_analise import pareto, tempo_deteccao, tendencia_diaria
        from core.ftq_visual import (
            cartoes_html, cores_turno, figura_barras, figura_calor, figura_diaria,
            figura_lollipop, figura_pareto,
        )

        inicio = datetime(2026, 11, 2, 6, 0)
        dados = pd.DataFrame([{
            "id": i, "jit": str(i), "produto": "GEM BODY" if i % 3 else "GEM ENGINE",
            "posto": f"P{i % 4}", "conector": f"X{i % 5}", "defeito": f"D{i % 6}",
            "turno": "1º turno" if i % 2 else "2º turno",
            "data_deteccao": inicio + timedelta(hours=7 * i),
            "data_ocorrencia": inicio + timedelta(hours=7 * i - 2),
            "tempo_deteccao_minutos": 120 + i, "status_saneamento": "COMPLETO",
        } for i in range(60)])
        diaria = figura_diaria(tendencia_diaria(dados))
        nomes = [t.name for t in diaria.data]
        self.assertIn("Média móvel 7 dias", nomes)
        self.assertEqual(len(diaria.data[0].x), 18)  # dias sem defeito também aparecem
        tabela = pareto(dados, "defeito", top=8)
        figura = figura_pareto(tabela, "defeito", len(dados), "Pareto")
        self.assertEqual(figura.data[1].yaxis, "y2")
        self.assertEqual([str(t) for t in figura.data[0].text],
                         [str(v) for v in tabela["Defeitos"]])
        barras = figura_barras(pareto(dados, "produto"), "produto", len(dados), "Produto")
        self.assertIn("40 (66,7%)", list(barras.data[0].text))
        self.assertEqual(len(figura_lollipop(tempo_deteccao(dados)).data), 3)
        calor = figura_calor(dados["data_ocorrencia"], "Calor")
        self.assertEqual(calor.data[0].z.sum(), 60)
        self.assertEqual(cores_turno(["2º turno", "(não identificado)", "1º turno"])
                         ["(não identificado)"], "#7f8c9a")
        html = cartoes_html([{"icone": "🧹", "rotulo": "<x>", "valor": "68%",
                              "progresso": 0.68}])
        self.assertIn("width:68%", html)
        self.assertIn("&lt;x&gt;", html)


class ImportacaoFTQTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.database_url = "sqlite:///" + (Path(self.temp_dir.name) / "ftq.db").as_posix()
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
        executar_sincronizacao(planejar_sincronizacao(exportacao([
            pessoa(1, "Michelle Pereira da Silva"), pessoa(2, "Joseane Silva Souza"),
            pessoa(3, "Joseane Aparecida Silva"), pessoa(4, "Simone Santos"),
        ]), "rh.xlsx", ADMIN), ADMIN)
        criar_registro("defeitos", {"codigo": "CAV ERRADA", "descricao": "Cavidade errada",
                                    "categoria": "MÉTODO", "criticidade": "ALTA"}, ADMIN)
        criar_registro("defeitos", {"codigo": "INVERTIDO", "descricao": "Circuito invertido",
                                    "categoria": "MÉTODO", "criticidade": "ALTA"}, ADMIN)
        self.produtos = {p["descricao"]: p["id"] for p in listar_registros("produtos", ADMIN)}

    def tearDown(self):
        self.env_patch.stop()
        engine_para_url(self.database_url).dispose()
        engine_para_url.cache_clear()
        self.temp_dir.cleanup()

    def test_import_sanitize_and_reimport(self):
        with self.assertRaises(PermissionError):
            planejar_importacao(planilha(LINHAS), "ftq.xlsx", LEITOR)
        plano = planejar_importacao(planilha(LINHAS), "ftq.xlsx", QUALIDADE)
        self.assertEqual((len(plano.novos), plano.duplicados), (4, 1))
        self.assertEqual(executar_importacao(plano, QUALIDADE)["registros"], 4)

        # resumo da Central: defeitos do último mês com dados + pendências
        from database.ftq_store import resumir_ftq

        brutos = carregar_registros(QUALIDADE)
        deteccao = pd.to_datetime(brutos["data_deteccao"])
        ultimo = deteccao.max()
        no_mes, rotulo, pendentes = resumir_ftq()
        self.assertEqual(no_mes, int((deteccao.dt.to_period("M") == ultimo.to_period("M")).sum()))
        self.assertEqual(rotulo, f"{ultimo.month:02d}/{ultimo.year}")
        self.assertEqual(pendentes, int((brutos["status_saneamento"] == "PENDENTE").sum()))

        dados = carregar_registros(QUALIDADE).set_index("jit")
        self.assertEqual(dados.loc["2", "turno"], "2º turno")  # turno 0 → horário 20h
        self.assertTrue(dados.loc["2", "turno_inferido"])
        self.assertEqual(dados.loc["1", "tempo_deteccao_minutos"], 60)
        self.assertTrue(pd.isna(dados.loc["3", "tempo_deteccao_minutos"]))  # negativo
        self.assertEqual(dados.loc["1", "operador"], "Michelle Pereira da Silva")
        self.assertEqual(dados.loc["4", "cav2_circuitos"], "745")

        pendencias = pendencias_agrupadas(QUALIDADE)
        textos = set(zip(pendencias["Pendência"], pendencias["Texto"]))
        self.assertIn(("produto", "GEM BODY"), textos)
        self.assertIn(("defeito", "TERMINAL DESLIGADO"), textos)
        self.assertIn(("operador", "JOSEANE SILVA"), textos)
        self.assertIn(("tempo negativo", "(ocorrido depois do lançamento)"), textos)

        # Saneamento: produto → postos criados; defeito criado; operador ligado.
        # JITs 1, 2 e 3 são "GEM BODY" (o 4 é de outro produto).
        self.assertEqual(registrar_alias("PRODUTO", "GEM BODY", self.produtos["BODY BSUV"],
                                         QUALIDADE), 3)
        postos = {p["descricao"] for p in listar_registros("postos", ADMIN)}
        self.assertIn("L_POSTO_09", postos)
        self.assertEqual(criar_defeito("TERMINAL DESLIGADO", "MÉTODO", "ALTA", QUALIDADE), 1)
        candidatos = candidatos_operador("JOSEANE SILVA", QUALIDADE)
        self.assertEqual(len(candidatos), 2)
        registrar_alias("OPERADOR", "JOSEANE SILVA", candidatos[0]["id"], QUALIDADE)
        dados = carregar_registros(QUALIDADE).set_index("jit")
        self.assertEqual(dados.loc["1", "status_saneamento"], "COMPLETO")
        self.assertEqual(dados.loc["3", "defeito"], "TERMINAL DESLIGADO")
        self.assertEqual(dados.loc["2", "status_saneamento"], "PENDENTE")  # posto/operador vazios

        # Reenvio: nada duplicado; e a equivalência aprendida vale na próxima.
        nova = LINHAS + [linha(5, deteccao=BASE + timedelta(hours=10))]
        replano = planejar_importacao(planilha(nova), "ftq2.xlsx", QUALIDADE)
        self.assertEqual((len(replano.novos), replano.duplicados), (1, 5))
        self.assertEqual(replano.novos[0]["produto_id"], self.produtos["BODY BSUV"])

        leitor = carregar_registros(LEITOR)
        self.assertNotIn("operador", leitor.columns)  # LGPD
        with self.assertRaises(PermissionError):
            pendencias_agrupadas(LEITOR)

    def test_unidentifiable_and_free_search(self):
        from database.ftq_store import (
            buscar_colaboradores,
            desfazer_ignorado,
            ignorar_texto,
            listar_ignorados,
        )

        executar_importacao(planejar_importacao(planilha(LINHAS), "ftq.xlsx", QUALIDADE),
                            QUALIDADE)
        # JIT 4: produto desconhecido (+ posto aguardando o produto).
        self.assertEqual(ignorar_texto("PRODUTO", "ALGO DESCONHECIDO", QUALIDADE), 1)
        dados = carregar_registros(QUALIDADE).set_index("jit")
        self.assertEqual(dados.loc["4", "status_saneamento"], "COMPLETO")
        self.assertEqual(dados.loc["4", "produto"], "ALGO DESCONHECIDO")  # segue nos gráficos
        textos = set(pendencias_agrupadas(QUALIDADE)["Texto"])
        self.assertNotIn("ALGO DESCONHECIDO", textos)
        self.assertEqual(len(listar_ignorados(QUALIDADE)), 1)

        # Vale para a próxima importação.
        replano = planejar_importacao(
            planilha([linha(9, linha_="ALGO DESCONHECIDO", defeito="CIRCUITO INVERTIDO")]),
            "ftq2.xlsx", QUALIDADE)
        self.assertEqual(replano.novos[0]["status_saneamento"], "COMPLETO")

        # Desfazer volta a cobrar.
        self.assertEqual(desfazer_ignorado("PRODUTO", "ALGO DESCONHECIDO", QUALIDADE), 1)
        self.assertEqual(carregar_registros(QUALIDADE).set_index("jit").loc["4", "status_saneamento"],
                         "PENDENTE")
        with self.assertRaises(ValueError):
            desfazer_ignorado("PRODUTO", "ALGO DESCONHECIDO", QUALIDADE)

        # Operador: ignorar e depois ligar de verdade (o vínculo alcança o registro).
        ignorar_texto("OPERADOR", "JOSEANE SILVA", QUALIDADE)
        self.assertNotIn("JOSEANE SILVA", set(pendencias_agrupadas(QUALIDADE)["Texto"]))
        achados = buscar_colaboradores("jos sou", QUALIDADE)
        self.assertEqual([p["descricao"] for p in achados], ["Joseane Silva Souza"])
        self.assertEqual(len(buscar_colaboradores("JOSEANE", QUALIDADE)), 2)
        registrar_alias("OPERADOR", "JOSEANE SILVA", achados[0]["id"], QUALIDADE)
        self.assertEqual(carregar_registros(QUALIDADE).set_index("jit").loc["3", "operador"],
                         "Joseane Silva Souza")
        self.assertEqual(len(listar_ignorados(QUALIDADE)), 0)
        with self.assertRaises(PermissionError):
            ignorar_texto("PRODUTO", "X", LEITOR)

    def test_screens(self):
        executar_importacao(planejar_importacao(planilha(LINHAS), "ftq.xlsx", QUALIDADE),
                            QUALIDADE)
        app = AppTest.from_function(_tela, args=(QUALIDADE, "QUALIDADE"), default_timeout=30)
        app.run()
        self.assertFalse(app.exception, app.exception)
        from core.ftq import secoes_ftq

        def abrir(secao):
            app.session_state["qmax_abas_ftq"] = secao
            app.run()

        secoes = secoes_ftq({"email": QUALIDADE, "perfil": "QUALIDADE"})
        self.assertIn("👥 Processo × Operador", secoes)
        self.assertIn("🧹 Saneamento", secoes)
        self.assertEqual(app.session_state["qmax_abas_ftq"], "📊 Painel")
        for secao in secoes:
            abrir(secao)
            self.assertFalse(app.exception, f"{secao}: {app.exception}")
            self.assertEqual(app.session_state["_qmax_abas_ftq_ultima"], secao)
        # Clicar de novo na aba ativa (desmarca) mantém a aba.
        abrir(None)
        self.assertEqual(app.session_state["qmax_abas_ftq"], secoes[-1])
        # Foco (drill-down) vale para as abas e pode ser limpo.
        abrir("📊 Painel")
        app.session_state["ftq_foco"] = ("posto", "L_POSTO_09")
        app.run()
        self.assertFalse(app.exception, app.exception)
        self.assertTrue(any("Focado em Posto" in m.value for m in app.markdown))
        next(b for b in app.button if b.key == "ftq_foco_limpar").click().run()
        self.assertNotIn("ftq_foco", app.session_state)
        # Saneamento de operador sem candidato: busca livre e "não identificável".
        abrir("🧹 Saneamento")
        escolha = next(o for o in app.selectbox(key="ftq_san_escolha").options
                       if o.startswith("operador · JOSEANE"))
        app.selectbox(key="ftq_san_escolha").set_value(escolha).run()
        app.text_input(key="ftq_san_busca_JOSEANE SILVA").set_value("zzz").run()
        self.assertFalse(app.exception, app.exception)
        self.assertTrue(any("Ninguém encontrado" in w.value for w in app.warning))
        next(b for b in app.button if b.key == "ftq_san_ign_operador_JOSEANE SILVA").click().run()
        self.assertFalse(app.exception, app.exception)
        self.assertNotIn("JOSEANE SILVA", set(pendencias_agrupadas(QUALIDADE)["Texto"]))
        leitor = AppTest.from_function(_tela, args=(LEITOR, "LEITOR"), default_timeout=30)
        leitor.run()
        self.assertFalse(leitor.exception, leitor.exception)
        secoes_leitor = secoes_ftq({"email": LEITOR, "perfil": "LEITOR"})
        self.assertNotIn("👥 Processo × Operador", secoes_leitor)
        self.assertNotIn("🧹 Saneamento", secoes_leitor)
        # Aba sem permissão guardada na sessão cai na primeira permitida.
        leitor.session_state["qmax_abas_ftq"] = "🧹 Saneamento"
        leitor.run()
        self.assertEqual(leitor.session_state["qmax_abas_ftq"], "📊 Painel")

    SURTO = {"dia": date.today(), "turno": "1º turno", "produto": "BODY BSUV",
             "posto": "L_POSTO_09", "conector": "A15_X5", "defeito": "CAVIDADE ERRADA",
             "ocorrencias": 4, "janela": "09:00–09:30"}

    def test_containment_rules(self):
        from database.audit_store import auditoria
        from database.engine import obter_engine
        from database.ftq_contencao_store import (
            ABERTA, CONCLUIDA, VENCIDA, cancelar_contencao, chave_surto, concluir_contencao,
            contencao_por_surto, criar_contencao, listar_contencoes, situacao,
        )

        dados = {"acao": "Segregar e retestar", "responsavel": "  Ana   Lima ",
                 "prazo": date.today()}
        with self.assertRaises(PermissionError):
            criar_contencao(self.SURTO, dados, LEITOR)
        for errado, trecho in (({"acao": "abc"}, "ação"), ({"responsavel": ""}, "responsável"),
                               ({"prazo": date.today() - timedelta(days=1)}, "passado"),
                               ({"prazo": None}, "prazo")):
            with self.subTest(trecho), self.assertRaisesRegex(ValueError, trecho):
                criar_contencao(self.SURTO, {**dados, **errado}, QUALIDADE)
        numero = criar_contencao(self.SURTO, dados, QUALIDADE)
        # mesmo surto escrito com espaços/caixa diferentes continua o mesmo surto
        variante = {**self.SURTO, "produto": " body  bsuv "}
        self.assertEqual(chave_surto(variante), chave_surto(self.SURTO))
        with self.assertRaisesRegex(ValueError, f"CT-{numero}"):
            criar_contencao(variante, dados, ADMIN)
        tabela = listar_contencoes(LEITOR)
        self.assertEqual(tabela.loc[0, "responsavel"], "Ana Lima")
        self.assertEqual(contencao_por_surto(tabela)[chave_surto(self.SURTO)]["id"], numero)

        with self.assertRaisesRegex(ValueError, "evidência"):
            concluir_contencao(numero, "ok", QUALIDADE)
        with self.assertRaises(PermissionError):
            concluir_contencao(numero, "Retestados 40 chicotes", LEITOR)
        concluir_contencao(numero, "Retestados 40 chicotes", QUALIDADE)
        with self.assertRaisesRegex(ValueError, "concluída"):
            cancelar_contencao(numero, "Aberta por engano", QUALIDADE)
        tabela = listar_contencoes(QUALIDADE)
        self.assertEqual(tabela.loc[0, ["status", "evidencia"]].tolist(),
                         [CONCLUIDA, "Retestados 40 chicotes"])
        # depois de concluída, o mesmo surto pode ganhar nova contenção (reincidência)
        segunda = criar_contencao(self.SURTO, dados, QUALIDADE)
        with self.assertRaisesRegex(ValueError, "motivo"):
            cancelar_contencao(segunda, "", QUALIDADE)
        cancelar_contencao(segunda, "Aberta em duplicidade", QUALIDADE)
        por_surto = contencao_por_surto(listar_contencoes(QUALIDADE))
        self.assertEqual(por_surto[chave_surto(self.SURTO)]["id"], numero)  # cancelada não conta

        self.assertEqual(situacao(ABERTA, date.today() - timedelta(days=1)), VENCIDA)
        self.assertEqual(situacao(ABERTA, date.today()), ABERTA)
        with obter_engine().connect() as conexao:
            tipos = [linha.tipo_alteracao for linha in conexao.execute(
                auditoria.select().where(auditoria.c.entidade_tipo == "CONTENÇÃO FTQ")
                .order_by(auditoria.c.id))]
        self.assertEqual(tipos, ["CRIAÇÃO", "CONCLUSÃO", "CRIAÇÃO", "CANCELAMENTO"])

    def test_containment_from_radar(self):
        from database.ftq_contencao_store import criar_contencao, listar_contencoes

        surto = [linha(10 + i, deteccao=BASE + timedelta(hours=9, minutes=10 * i))
                 for i in range(3)]
        executar_importacao(planejar_importacao(planilha(LINHAS + surto), "ftq.xlsx",
                                                QUALIDADE), QUALIDADE)
        app = AppTest.from_function(_tela, args=(QUALIDADE, "QUALIDADE"), default_timeout=30)
        app.session_state["qmax_abas_ftq"] = "🚨 Radar de surtos"
        app.run()
        self.assertFalse(app.exception, app.exception)
        tabela = app.dataframe(key="ftq_surtos_tabela").value
        self.assertEqual(tabela.loc[0, ["Ocorrências", "Contenção"]].tolist(), [4, "—"])
        app.session_state["ftq_surtos_tabela"] = {
            "selection": {"rows": [0], "columns": [], "cells": []}}
        app.run()
        self.assertFalse(app.exception, app.exception)
        app.text_area(key="ftq_ct_acao").set_value("Segregar e retestar o lote")
        app.text_input(key="ftq_ct_resp").set_value("Ana Lima")
        next(b for b in app.button if "Gerar ação" in b.label).click().run()
        self.assertFalse(app.exception, app.exception)
        criadas = listar_contencoes(QUALIDADE)
        self.assertEqual(len(criadas), 1)
        self.assertEqual(criadas.loc[0, ["posto", "ocorrencias", "janela"]].tolist(),
                         ["L_POSTO_09", 4, "09:00–09:20"])
        self.assertEqual(app.dataframe(key="ftq_surtos_tabela").value.loc[0, "Contenção"],
                         f"CT-{criadas.loc[0, 'id']} 🟢 aberta")
        self.assertTrue(any("Segregar e retestar o lote" in m.value for m in app.markdown))

        # Encerrar pela lista de contenções abertas.
        app.text_input(key="ftq_ct_texto").set_value("Lote retestado, sem novos defeitos")
        next(b for b in app.button if b.key == "ftq_ct_concluir").click().run()
        self.assertFalse(app.exception, app.exception)
        self.assertEqual(listar_contencoes(QUALIDADE).loc[0, "status"], "CONCLUÍDA")

        # Leitor vê a coluna, mas não abre nem encerra.
        criar_contencao({**self.SURTO, "dia": BASE.date(), "turno": "2º turno"},
                        {"acao": "Outra contenção", "responsavel": "Bia",
                         "prazo": date.today()}, QUALIDADE)
        leitor = AppTest.from_function(_tela, args=(LEITOR, "LEITOR"), default_timeout=30)
        leitor.session_state["qmax_abas_ftq"] = "🚨 Radar de surtos"
        leitor.session_state["ftq_surtos_tabela"] = {
            "selection": {"rows": [0], "columns": [], "cells": []}}
        leitor.run()
        self.assertFalse(leitor.exception, leitor.exception)
        self.assertFalse([b for b in leitor.button if b.key == "ftq_ct_concluir"])
        self.assertFalse([b for b in leitor.button if "Gerar ação" in (b.label or "")])


if __name__ == "__main__":
    unittest.main()
