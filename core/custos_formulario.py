"""Exporta os custos no layout do "Formulário Regime de Competência" (Excel).

As colunas ficam nas mesmas posições da planilha original (B a W), então o
arquivo serve para Finanças e também pode ser lido de volta pela importação.
"""

from __future__ import annotations

from io import BytesIO
from typing import Any, Iterable, Mapping

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

from database.cnq_store import ETAPAS_DPE, MESES

_COLUNAS = {
    "B": ("Ent", 8.8), "C": ("Conta", 7), "D": ("Sub Conta", 10.2), "E": ("C. Custo", 8.8),
    "G": ("REF", 8.8), "H": ("Projeto", 9.1), "I": ("Valor", 15), "K": ("Período Serviço", 14),
    "M": ("EMPRESA", 14), "N": ("CUSTO COM", 24), "O": ("DESCRIÇÃO", 80), "P": ("Contrato", 9),
    "Q": ("Observações", 50),
}
_COLUNAS_DPE = "RSTUVW"
_PRIMEIRA_LINHA = 7
_REAIS = '"R$" #,##0.00'

_NEGRITO = Font(bold=True)
_CENTRO = Alignment(horizontal="center", vertical="center", wrap_text=True)
_FUNDO = PatternFill("solid", fgColor="D9D9D9")
_DESTAQUE = PatternFill("solid", fgColor="FF6600")
_BORDA = Border(*(Side(style="thin", color="A6A6A6") for _ in range(4)))


def _texto(aba, celula: str, valor: Any) -> Any:
    alvo = aba[celula]
    alvo.value = str(valor)
    alvo.data_type = "s"  # texto digitado começando com "=" não vira fórmula
    return alvo


def _etapa(linha: Mapping[str, Any], etapa: int) -> str:
    feita = linha["etapas"].get(etapa)
    if feita:
        return f"{feita['data']:%d/%m/%Y} - {feita['responsavel']}"
    return "Concluída antes do sistema" if linha["dpe_encerrada"] else ""


def gerar_formulario(linhas: Iterable[Mapping[str, Any]], emissor: str) -> bytes:
    livro = Workbook()
    aba = livro.active
    aba.title = "Provisões"
    aba["B2"] = "FORMULÁRIO REGIME DE COMPETÊNCIA"
    aba["R2"] = "Tratativas para emissão de Nota Fiscal de Terceiros\n(Custo com Contenção Externa)"
    aba.merge_cells("B2:Q2")
    aba.merge_cells("R2:W5")
    aba.merge_cells("C4:G4")
    for celula in ("B2", "R2"):
        aba[celula].font, aba[celula].alignment = Font(bold=True, size=13), _CENTRO
    for celula, valor in (("B4", "Emissor:"), ("I4", "DEPARTAMENTO"), ("M4", "ENTIDADE"),
                          ("P4", "SUPERV.")):
        aba[celula] = valor
        aba[celula].font = _NEGRITO
    for celula, valor in (("C4", emissor), ("K4", "Qualidade"), ("O4", "APTIV Pinhal"),
                          ("Q4", "")):
        _texto(aba, celula, valor)
        aba[celula].font, aba[celula].fill = Font(bold=True, color="FFFFFF"), _DESTAQUE

    titulos = {**{letra: titulo for letra, (titulo, _) in _COLUNAS.items()},
               **dict(zip(_COLUNAS_DPE, ETAPAS_DPE))}
    for letra, titulo in titulos.items():
        celula = aba[f"{letra}6"]
        celula.value, celula.font, celula.fill = titulo, _NEGRITO, _FUNDO
        celula.alignment, celula.border = _CENTRO, _BORDA
        aba.column_dimensions[letra].width = _COLUNAS[letra][1] if letra in _COLUNAS else 20
    for letra in "AFJL":  # colunas estreitas de separação, como no original
        aba.column_dimensions[letra].width = 1.5
    aba.row_dimensions[6].height = 60

    numero = _PRIMEIRA_LINHA - 1
    for numero, linha in enumerate(linhas, _PRIMEIRA_LINHA):
        textos = {
            "B": linha["ent"], "C": linha["conta"], "D": linha["sub_conta"],
            "E": linha["centro_custo"], "G": linha["ref"], "H": linha["cliente"],
            "K": MESES[linha["mes"] - 1], "M": linha["empresa"], "N": linha["tipo"],
            "O": linha["descricao"], "P": "SIM" if linha["contrato"] else "NÃO",
            "Q": linha["observacao"],
        }
        if linha["terceiro_id"] is not None:
            textos.update({letra: _etapa(linha, etapa)
                           for etapa, letra in enumerate(_COLUNAS_DPE, 1)})
        for letra in titulos:
            if textos.get(letra):
                _texto(aba, f"{letra}{numero}", textos[letra])
            aba[f"{letra}{numero}"].border = _BORDA
        aba[f"I{numero}"].value = linha["valor"]
        aba[f"I{numero}"].number_format = _REAIS

    if numero >= _PRIMEIRA_LINHA:
        total = numero + 2
        aba[f"G{total}"] = "TOTAL"
        # A soma acompanha todas as linhas (na planilha antiga ela parava antes).
        aba[f"I{total}"] = f"=SUM(I{_PRIMEIRA_LINHA}:I{numero})"
        aba[f"I{total}"].number_format = _REAIS
        aba[f"G{total}"].font = aba[f"I{total}"].font = _NEGRITO
        aba.auto_filter.ref = f"B6:W{numero}"
    aba.freeze_panes = "B7"
    saida = BytesIO()
    livro.save(saida)
    return saida.getvalue()


__all__ = ["gerar_formulario"]
