import unittest
from datetime import date

from core.audit import registro_auditoria
from core.observability import medir_tempo
from core.business_rules import (
    PERFIS_SISTEMA,
    perfil_permitido,
    situacao_prazo_etapa,
    status_cn,
    status_etapa,
)


class BusinessRulesTests(unittest.TestCase):
    def test_situacao_prazo_etapa(self):
        hoje = date(2026, 6, 10)
        casos = [
            (("2026-06-30", None, None, "Média"), ("NO PRAZO", 20)),
            (("2026-06-17", None, None, "Média"), ("A VENCER", 7)),
            (("2026-06-10", None, None, "Média"), ("A VENCER", 0)),
            (("2026-06-09", None, None, "Média"), ("VENCIDA", -1)),
            (("2026-06-04", None, None, "Média"), ("VENCIDA", -6)),
            (("2026-06-03", None, None, "Média"), ("CRÍTICA", -7)),
            (("2026-06-08", None, None, "Alta"), ("VENCIDA", -2)),
            (("2026-06-07", None, None, "Alta"), ("CRÍTICA", -3)),
            (("NA", None, None, "Alta"), ("SEM PRAZO", None)),
            (("2026-06-01", "2026-06-02", None, "Alta"), ("CONCLUÍDA", None)),
            (("2026-06-01", None, "2026-06-02", "Alta"), ("CONCLUÍDA", None)),
        ]
        for argumentos, esperado in casos:
            with self.subTest(argumentos=argumentos):
                self.assertEqual(situacao_prazo_etapa(*argumentos, hoje), esperado)

    def test_status_etapa_concluida_por_recebimento(self):
        self.assertEqual(
            status_etapa("2025-01-01", None, date(2026, 1, 1), "2025-12-20"),
            "CONCLUÍDO",
        )

    def test_status_cn_prioriza_atraso(self):
        etapas = [
            {"data_planejada": "2025-01-01", "data_conclusao": None, "data_recebimento": None},
            {"data_planejada": "2027-01-01", "data_conclusao": None, "data_recebimento": None},
        ]
        self.assertEqual(status_cn(etapas, date(2026, 1, 1)), "ATRASADO")

    def test_status_cn_implementado_quando_todas_concluidas(self):
        etapas = [
            {"data_planejada": "2025-01-01", "data_conclusao": "2025-12-01", "data_recebimento": None},
            {"data_planejada": "2025-02-01", "data_conclusao": None, "data_recebimento": "2025-12-02"},
        ]
        self.assertEqual(status_cn(etapas, date(2026, 1, 1)), "IMPLEMENTADO")

    def test_perfil_permitido_normaliza_maiusculas(self):
        self.assertIn("ADMIN", PERFIS_SISTEMA)
        self.assertTrue(perfil_permitido(" admin ", {"ADMIN"}))
        self.assertFalse(perfil_permitido("LEITOR", {"ADMIN", "QUALIDADE"}))

    def test_registro_auditoria_normaliza_valores_e_tipo(self):
        registro = registro_auditoria(
            " admin@example.com ", "CN-1", "Prazo", None, "2026-10-30", "", "Teste"
        )
        self.assertEqual(registro["usuario"], "admin@example.com")
        self.assertEqual(registro["valor_antigo"], "")
        self.assertEqual(registro["valor_novo"], "2026-10-30")
        self.assertEqual(registro["tipo_alteracao"], "EDIÇÃO")
        self.assertEqual(registro["detalhe"], "Teste")

    def test_medir_tempo_preserva_retorno_da_funcao(self):
        @medir_tempo("teste_unitario")
        def calcular():
            return 42

        self.assertEqual(calcular(), 42)


if __name__ == "__main__":
    unittest.main()
