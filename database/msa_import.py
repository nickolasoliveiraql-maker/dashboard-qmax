"""Leitura da matriz de MSA ("2- SIQ MSA .xlsm", aba MSA) — ciclo M1.

Puro (sem banco). O cabeçalho é achado pelos títulos (ASM, ESTUDO, ÚLTIMO
ESTUDO…) e não por posição. Importa só o que é digitado na planilha: nº ASM,
relatório, equipamento, descrição, tipo de estudo, data do último estudo e
sistema de medição. PRÓXIMO ESTUDO e STATUS são fórmulas (o sistema
recalcula) e VERIFICAÇÃO ANUAL é uma coluna oculta que não é usada.

Linhas sem nº ASM (as notas no fim da tabela) são ignoradas; qualquer outro
problema recusa o arquivo inteiro, com o número da linha.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from io import BytesIO
import re
import unicodedata
import warnings
import zipfile

from openpyxl import load_workbook

from core.msa_calculo import tipo_estudo

TAMANHO_MAXIMO = 15 * 1024 * 1024
_LINHAS_CABECALHO = 30
_SEM_EQUIPAMENTO = {"", "-", "--", "---", "—", "N/A", "NA"}
_COLUNAS = {  # campo → título na planilha (sem acento, maiúsculo)
    "asm": "ASM",
    "relatorio": "RELATORIO",
    "equipamento": "NUMERO EQUIPAMENTO",
    "descricao": "EQUIPAMENTO",
    "tipo": "ESTUDO",
    "data": "ULTIMO ESTUDO",
    "sistema": "SISTEMA DE MEDICAO",
}


@dataclass(frozen=True)
class LinhaMatriz:
    linha: int
    asm: int
    relatorio: str
    equipamento: str      # "" quando a matriz traz "---" (inspeção visual)
    descricao: str
    tipo: str
    data: date
    sistema: str


def _titulo(valor) -> str:
    texto = unicodedata.normalize("NFKD", str(valor or ""))
    texto = "".join(c for c in texto if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", texto).strip().upper()


def texto_limpo(valor, limite: int) -> str:
    texto = re.sub(r"\s+", " ", str(valor if valor is not None else "")).strip()
    return texto[:limite]


def equipamento_limpo(valor) -> str:
    texto = texto_limpo(valor, 120)
    return "" if texto.upper() in _SEM_EQUIPAMENTO else texto


def relatorio_limpo(valor) -> str:
    if isinstance(valor, float) and valor.is_integer():
        valor = int(valor)
    return texto_limpo(valor, 40)


def ler_matriz(conteudo: bytes) -> list[LinhaMatriz]:
    if not conteudo:
        raise ValueError("Arquivo vazio.")
    if len(conteudo) > TAMANHO_MAXIMO:
        raise ValueError("Arquivo maior que 15 MB.")
    if not zipfile.is_zipfile(BytesIO(conteudo)):
        raise ValueError("Envie a matriz em Excel (.xlsm ou .xlsx).")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            livro = load_workbook(BytesIO(conteudo), data_only=True, read_only=True)
    except Exception as erro:  # openpyxl levanta tipos variados para arquivo estragado
        raise ValueError("Não foi possível abrir a matriz como Excel.") from erro
    try:
        abas = sorted(livro.worksheets, key=lambda a: _titulo(a.title) != "MSA")
        for aba in abas:
            linhas = _ler_aba(aba)
            if linhas is not None:
                return linhas
    finally:
        livro.close()
    raise ValueError('Não achei a tabela da matriz (colunas "ASM", "ESTUDO", "ÚLTIMO ESTUDO"…).')


def _ler_aba(aba) -> list[LinhaMatriz] | None:
    linhas = aba.iter_rows(values_only=True)
    for numero, valores in enumerate(linhas, start=1):
        if numero > _LINHAS_CABECALHO:
            return None
        titulos = [_titulo(v) for v in valores]
        if all(t in titulos for t in _COLUNAS.values()):
            colunas = {campo: titulos.index(t) for campo, t in _COLUNAS.items()}
            return _ler_tabela(linhas, numero, colunas)
    return None


def _data(valor, numero: int) -> date:
    if isinstance(valor, datetime):
        return valor.date()
    if isinstance(valor, date):
        return valor
    raise ValueError(f"Linha {numero}: ÚLTIMO ESTUDO não é uma data "
                     f"({texto_limpo(valor, 20) or 'vazio'}).")


def _asm(valor, numero: int) -> int | None:
    if valor is None or (isinstance(valor, str) and not valor.strip()):
        return None
    if isinstance(valor, bool):
        raise ValueError(f"Linha {numero}: nº ASM inválido.")
    try:
        inteiro = int(float(str(valor).strip().replace(",", ".")))
    except ValueError:
        raise ValueError(f"Linha {numero}: nº ASM não é número ({texto_limpo(valor, 20)}).") from None
    if inteiro <= 0 or float(str(valor).strip().replace(",", ".")) != inteiro:
        raise ValueError(f"Linha {numero}: nº ASM deve ser inteiro positivo.")
    return inteiro


def _ler_tabela(linhas, cabecalho: int, colunas: dict[str, int]) -> list[LinhaMatriz]:
    lidas: list[LinhaMatriz] = []
    vistos: dict[int, int] = {}
    for numero, valores in enumerate(linhas, start=cabecalho + 1):
        def valor(campo):
            indice = colunas[campo]
            return valores[indice] if indice < len(valores) else None

        asm = _asm(valor("asm"), numero)
        if asm is None:
            continue  # linha vazia ou nota
        if asm in vistos:
            raise ValueError(f"Linha {numero}: o nº ASM {asm} já apareceu na linha {vistos[asm]}.")
        vistos[asm] = numero
        try:
            tipo = tipo_estudo(valor("tipo"))
        except ValueError as erro:
            raise ValueError(f"Linha {numero}: {erro}") from None
        descricao = texto_limpo(valor("descricao"), 120).upper()
        sistema = texto_limpo(valor("sistema"), 200).upper()
        if not descricao:
            raise ValueError(f"Linha {numero}: falta a descrição do EQUIPAMENTO.")
        if not sistema:
            raise ValueError(f"Linha {numero}: falta o SISTEMA DE MEDIÇÃO.")
        lidas.append(LinhaMatriz(
            linha=numero, asm=asm, relatorio=relatorio_limpo(valor("relatorio")),
            equipamento=equipamento_limpo(valor("equipamento")), descricao=descricao,
            tipo=tipo, data=_data(valor("data"), numero), sistema=sistema,
        ))
    if not lidas:
        raise ValueError("A matriz não tem nenhum estudo com nº ASM.")
    return lidas


__all__ = ["LinhaMatriz", "TAMANHO_MAXIMO", "equipamento_limpo", "ler_matriz",
           "relatorio_limpo", "texto_limpo"]
