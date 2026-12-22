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


@dataclass
class Relatorio:
    aba: str
    linha_cabecalho: int
    producao: dict[date, int] = field(default_factory=dict)  # só dias preenchidos
    sem_valor: int = 0                                        # dias ainda sem produção real
    veiculo: str = ""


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
            _ler_tabela(relatorio, linhas, numero, textos.index(_COLUNA_DATA),
                        textos.index(_COLUNA_REAL))
            if not relatorio.producao and not relatorio.sem_valor:
                raise ValueError("A tabela diária do relatório não tem nenhuma data.")
            return relatorio
    return None


def _ler_tabela(relatorio: Relatorio, linhas, cabecalho: int, col_data: int, col_real: int):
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
        if pecas is None:
            relatorio.sem_valor += 1
        else:
            relatorio.producao[data] = pecas


__all__ = ["Relatorio", "TAMANHO_MAXIMO", "TURNOS", "ler_relatorio", "turno_do_nome"]
