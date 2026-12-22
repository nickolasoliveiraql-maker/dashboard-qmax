"""Leitura do relatório de curva da Engenharia (.xlsm/.xlsx) — ciclo A3.

Puro (sem banco). Lê só os valores gravados pelo Excel (macros não rodam):
a tabela diária é achada pelos títulos "Data" e "Real production", e não
por posição fixa. Linhas sem produção real preenchida (dias futuros) são
ignoradas; um valor inválido na coluna de produção recusa o arquivo inteiro.

O turno vem do nome do arquivo ("1ºT", "2º T"), porque o cabeçalho do
relatório do 2º turno é cópia do 1º e diz "1º TURNO".
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from io import BytesIO
import re
import unicodedata
import warnings
import zipfile

from openpyxl import load_workbook

TURNOS = ("1º", "2º", "3º")
TAMANHO_MAXIMO = 15 * 1024 * 1024
_LINHAS_CABECALHO = 300
_COLUNA_DATA = "data"
_COLUNA_REAL = "real production"
_COLUNA_PLANEJADA = "planned production"
# Ruído binário do Excel (11,5 × 8,1 = 93,14999999999999): 6 casas bastam para
# peças por turno e devolvem o valor que a planilha mostra.
_CASAS_PLANEJADO = Decimal("0.000001")


@dataclass
class Relatorio:
    aba: str
    linha_cabecalho: int
    producao: dict[date, int] = field(default_factory=dict)  # só dias preenchidos
    sem_valor: int = 0                                        # dias ainda sem produção real
    veiculo: str = ""
    # Produção planejada por data (None = célula com erro, ex.: #REF!)
    planejado: dict[date, Decimal | None] = field(default_factory=dict)


def _texto(valor) -> str:
    texto = unicodedata.normalize("NFKC", str(valor or "")).replace("\n", " ")
    return re.sub(r"\s+", " ", texto).strip().casefold()


def turno_do_nome(nome: str) -> str | None:
    """'01-Curva ... 1ºT ...' → '1º'; '02-Curva ... 2º T ...' → '2º'."""
    achado = re.search(r"(?<!\d)([123])\s*[º°o]\s*(?:t\b|t(?=urno)|turno\b|t\s)",
                       nome or "", re.IGNORECASE)
    return f"{achado.group(1)}º" if achado else None


def _pecas(valor, linha: int) -> int | None:
    if valor is None or (isinstance(valor, str) and not valor.strip()):
        return None
    if isinstance(valor, bool):
        raise ValueError(f"Linha {linha}: produção real inválida.")
    if isinstance(valor, str):
        texto = valor.strip()
        if texto.startswith("#"):
            raise ValueError(f"Linha {linha}: produção real com erro do Excel ({texto}).")
        try:
            valor = float(texto.replace(",", "."))
        except ValueError:
            raise ValueError(f"Linha {linha}: produção real não é número ({texto[:20]}).") from None
    if not isinstance(valor, (int, float)) or valor != valor:
        raise ValueError(f"Linha {linha}: produção real inválida.")
    if valor < 0 or float(valor) != int(valor):
        raise ValueError(f"Linha {linha}: a produção real deve ser um número inteiro de peças.")
    return int(valor)


def ler_relatorio(conteudo: bytes) -> Relatorio:
    if not conteudo:
        raise ValueError("Arquivo vazio.")
    if len(conteudo) > TAMANHO_MAXIMO:
        raise ValueError("Arquivo maior que 15 MB.")
    if not zipfile.is_zipfile(BytesIO(conteudo)):
        raise ValueError("Envie o relatório em Excel (.xlsm ou .xlsx).")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            livro = load_workbook(BytesIO(conteudo), data_only=True, read_only=True)
    except Exception as erro:  # openpyxl levanta tipos variados para arquivo estragado
        raise ValueError("Não foi possível abrir o relatório como Excel.") from erro
    try:
        for aba in livro.worksheets:
            relatorio = _ler_aba(aba)
            if relatorio is not None:
                return relatorio
    finally:
        livro.close()
    raise ValueError('Não achei a tabela diária com as colunas "Data" e "Real production".')


def _ler_aba(aba) -> Relatorio | None:
    linhas = aba.iter_rows(values_only=True)
    veiculo = ""
    for numero, valores in enumerate(linhas, start=1):
        if numero > _LINHAS_CABECALHO:
            return None
        textos = [_texto(v) for v in valores]
        for texto in textos:
            if texto.startswith("veículo:") and not veiculo:
                veiculo = texto.split(":", 1)[1].strip().upper()
        if _COLUNA_DATA in textos and _COLUNA_REAL in textos:
            relatorio = Relatorio(aba.title, numero, veiculo=veiculo)
            col_plan = textos.index(_COLUNA_PLANEJADA) if _COLUNA_PLANEJADA in textos else None
            _ler_tabela(relatorio, linhas, numero, textos.index(_COLUNA_DATA),
                        textos.index(_COLUNA_REAL), col_plan)
            if not relatorio.producao and not relatorio.sem_valor:
                raise ValueError("A tabela diária do relatório não tem nenhuma data.")
            return relatorio
    return None


def _planejado(valor) -> Decimal | None:
    """Produção planejada do turno; ``None`` para erro do Excel ou vazio."""
    if isinstance(valor, bool) or not isinstance(valor, (int, float)) or valor != valor:
        return None
    if valor < 0:
        return None
    return Decimal(repr(valor)).quantize(_CASAS_PLANEJADO).normalize()


def _ler_tabela(relatorio: Relatorio, linhas, cabecalho: int, col_data: int, col_real: int,
                col_plan: int | None = None):
    iniciou, vistas = False, set()
    for numero, valores in enumerate(linhas, start=cabecalho + 1):
        data = valores[col_data] if col_data < len(valores) else None
        if isinstance(data, datetime):
            data = data.date()
        if not isinstance(data, date):
            if iniciou and data in (None, ""):
                break          # fim da tabela
            if iniciou:
                raise ValueError(f"Linha {numero}: data inválida ({str(data)[:20]}).")
            continue           # sub-cabeçalho (Planned/Real) antes da primeira data
        iniciou = True
        pecas = _pecas(valores[col_real] if col_real < len(valores) else None, numero)
        if data in vistas:
            raise ValueError(f"Linha {numero}: a data {data:%d/%m/%Y} aparece duas vezes.")
        vistas.add(data)
        if col_plan is not None:
            relatorio.planejado[data] = _planejado(
                valores[col_plan] if col_plan < len(valores) else None)
        if pecas is None:
            relatorio.sem_valor += 1
        else:
            relatorio.producao[data] = pecas


def planilha_ftq_plan(linhas, turno: str, projeto: str) -> bytes:
    """Tabela do FTQ Plan (coluna M da curva da engenharia) em .xlsx.
    ``linhas``: ``core.arranque_calculo.LinhaPlano``. Os valores saem
    arredondados (meio para cima) só aqui: meta com 2 casas, FTQ Plan com 4."""
    from openpyxl import Workbook
    from openpyxl.styles import Font

    from core.arranque_calculo import arredondar

    livro = Workbook()
    aba = livro.active
    aba.title = f"FTQ Plan {turno} turno"
    aba.append([f"FTQ Plan — {projeto} — {turno} turno"])
    aba.append(["FTQ Plan = meta da curva da qualidade (PPM) × produção planejada ÷ 1.000.000"])
    aba.append([])
    aba.append(["Data", "Dia da curva", "Turno", "Produção planejada", "Meta (PPM)",
                "FTQ Plan (defeitos)"])
    for celula in aba[4]:
        celula.font = Font(bold=True)
    aba["A1"].font = Font(bold=True, size=13)
    for item in linhas:
        aba.append([
            item.data, item.dia, turno,
            None if item.planejado is None else float(item.planejado),
            None if item.meta is None else float(arredondar(item.meta, 2)),
            None if item.ftq_plan is None else float(arredondar(item.ftq_plan, 4)),
        ])
    for linha in aba.iter_rows(min_row=5):
        linha[0].number_format = "DD/MM/YYYY"
        linha[3].number_format = "0.00"
        linha[4].number_format = "#,##0.00"
        linha[5].number_format = "0.0000"
    for coluna, largura in zip("ABCDEF", (12, 13, 8, 19, 13, 19)):
        aba.column_dimensions[coluna].width = largura
    saida = BytesIO()
    livro.save(saida)
    return saida.getvalue()


__all__ = ["Relatorio", "TAMANHO_MAXIMO", "TURNOS", "ler_relatorio", "planilha_ftq_plan",
           "turno_do_nome"]
