import unittest

from core.ui_feedback import (
    STATUS_CORES,
    STATUS_ICONES,
    STATUS_ROTULOS,
    formatar_status,
    mensagem_erro_operacao,
    normalizar_status_visual,
)


class UIFeedbackTests(unittest.TestCase):
    def test_status_aliases_share_canonical_labels_and_colors(self):
        self.assertEqual(normalizar_status_visual(" atrasada "), "ATRASADO")
        self.assertEqual(formatar_status("PROGRAMADA"), "Programado")
        self.assertEqual(formatar_status("ATRASADA", incluir_icone=True), "🔴 Atrasado")
        self.assertEqual(STATUS_CORES["ATRASADO"], "#e05252")
        self.assertEqual(STATUS_ICONES["ATRASADO"], "🔴")
        self.assertEqual(STATUS_ROTULOS["ATRASADO"], "Atrasado")

    def test_unknown_and_empty_statuses_remain_understandable(self):
        self.assertEqual(formatar_status("EM REVISÃO"), "EM REVISÃO")
        self.assertEqual(formatar_status(None), "Não informado")
        self.assertEqual(formatar_status(""), "Não informado")

    def test_operation_error_message_keeps_context_and_reason(self):
        self.assertEqual(
            mensagem_erro_operacao("Falha ao salvar", ValueError("campo inválido")),
            "Falha ao salvar: campo inválido",
        )


if __name__ == "__main__":
    unittest.main()
