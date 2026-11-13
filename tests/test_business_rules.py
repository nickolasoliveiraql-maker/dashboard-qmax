import unittest
from datetime import date

from core.audit import registro_auditoria
from core.observability import medir_tempo
from core.business_rules import PERFIS_SISTEMA, perfil_permitido, status_cn, status_etapa


class BusinessRulesTests(unittest.TestCase):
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
