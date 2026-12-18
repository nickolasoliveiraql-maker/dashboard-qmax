"""Importação única dos gestores e metas da aba "Target Gerência".

Lê, da planilha Conectados com a Qualidade:
- os blocos de gestores (Reg, GERENTE, PESO): o 1º são os gerentes e os
  seguintes, com o mesmo cabeçalho, os líderes por turno → gestores da
  meta, ligados ao cadastro de colaboradores pela matrícula;
- a tabela "TARGET ANUAL" (ano → meta mensal) → metas por ano.

Não sobrescreve nada: gestores já cadastrados e anos com meta definida são
ignorados (os valores atuais podem ser editados na tela). Só ADMIN.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from io import BytesIO
from typing import Any, BinaryIO

import openpyxl
import pandas as pd
from sqlalchemy import select

from core.auth import exigir_permissao
from core.text_utils import chave_coluna, normalizar_codigo
from database.engine import inicializar_esquema, obter_engine
from database.master_data import CADASTROS
from database.metas_store import (
    PAPEL_GERENTE,
    PAPEL_LIDER,
    adicionar_gestor,
    definir_meta_mensal,
    metas_ano,
    metas_gestores,
)


PERMISSAO = "cartoes.importar"
MOTIVO = "Importação da aba Target Gerência"


@dataclass
class PlanoTarget:
    arquivo: str
    gestores: list[dict[str, Any]] = field(default_factory=list)
    metas: dict[int, int] = field(default_factory=dict)
    avisos: list[str] = field(default_factory=list)

    def tabela(self) -> pd.DataFrame:
        return pd.DataFrame(
            self.gestores, columns=["Matrícula", "Gestor", "Papel", "Peso", "Situação"]
        )


def _numero(valor: Any) -> float | None:
    try:
        return float(str(valor).replace(",", "."))
    except (TypeError, ValueError):
        return None


def ler_aba_target(arquivo: str | bytes | BinaryIO) -> tuple[list[dict], dict[int, int]]:
    origem = BytesIO(arquivo) if isinstance(arquivo, (bytes, bytearray)) else arquivo
    try:
        livro = openpyxl.load_workbook(origem, read_only=True, data_only=True)
    except Exception as erro:
        raise ValueError("Não foi possível ler o arquivo como planilha Excel.") from erro
    try:
        aba = next(
            (livro[n] for n in livro.sheetnames
             if chave_coluna(n).startswith("TARGET GER") and "DADOS" not in chave_coluna(n)),
            None,
        )
        if aba is None:
            raise ValueError("A planilha não tem a aba 'Target Gerência'.")
        linhas = list(aba.iter_rows(values_only=True))
    finally:
        livro.close()
    gestores, metas = [], {}
    indices = None
    blocos = 0  # 1º bloco = gerentes; os seguintes = líderes (mesmo cabeçalho)
    for linha in linhas:
        chaves = [chave_coluna(v) for v in linha]
        if {"REG", "GERENTE", "PESO"} <= set(chaves):  # cabeçalho = novo bloco
            indices = (chaves.index("REG"), chaves.index("GERENTE"), chaves.index("PESO"))
            blocos += 1
            continue
        # Tabela "TARGET ANUAL": ano (>= 2000) seguido da meta, em qualquer coluna.
        for posicao in range(len(linha) - 1):
            ano, meta = _numero(linha[posicao]), _numero(linha[posicao + 1])
            if ano and meta and 2000 <= ano <= 2100 and ano == int(ano) and meta > 0 \
                    and posicao > (indices[2] if indices else 0) + 5:
                metas[int(ano)] = int(round(meta))
        if indices is not None:
            registro, nome, peso = (linha[i] if i < len(linha) else None for i in indices)
            if registro is None and nome is None:
                continue
            if chave_coluna(nome).startswith("TOTAL"):
                indices = None  # fim do bloco
                continue
            if _numero(peso) is None or registro is None:
                continue
            gestores.append({
                "Matrícula": str(registro).removesuffix(".0").strip(),
                "Gestor": str(nome).strip(), "Peso": _numero(peso),
                "Papel": PAPEL_GERENTE if blocos == 1 else PAPEL_LIDER,
            })
    return gestores, metas


def planejar_target(
    arquivo: str | bytes | BinaryIO, nome_arquivo: str, usuario: str,
    database_url: str | None = None,
) -> PlanoTarget:
    gestores, metas = ler_aba_target(arquivo)
    plano = PlanoTarget(arquivo=nome_arquivo)
    colaboradores = CADASTROS["colaboradores"].tabela
    inicializar_esquema(database_url)
    with obter_engine(database_url).connect() as conexao:
        exigir_permissao(conexao, usuario, PERMISSAO)
        por_codigo = {
            l.codigo_chave: l for l in conexao.execute(
                select(colaboradores.c.id, colaboradores.c.codigo_chave,
                       colaboradores.c.descricao, colaboradores.c.ativo))
        }
        ja_gestores = {
            (linha.gestor_id, linha.papel)
            for linha in conexao.execute(select(metas_gestores.c.gestor_id, metas_gestores.c.papel))
        }
        anos_definidos = set(conexao.execute(select(metas_ano.c.ano)).scalars())
    for gestor in gestores:
        pessoa = por_codigo.get(normalizar_codigo(gestor["Matrícula"]))
        if pessoa is None or not pessoa.ativo:
            situacao = "Matrícula fora do cadastro ativo (sincronize o RH)"
        elif (pessoa.id, gestor["Papel"]) in ja_gestores:
            situacao = "Já cadastrado (ignorado)"
        else:
            situacao = "Será incluído"
            gestor["id"] = pessoa.id
        plano.gestores.append({**gestor, "Situação": situacao})
    plano.metas = {ano: meta for ano, meta in metas.items() if ano not in anos_definidos}
    if not gestores:
        plano.avisos.append("Nenhum gestor encontrado na aba (cabeçalho Reg/GERENTE/PESO).")
    return plano


def executar_target(plano: PlanoTarget, usuario: str, database_url: str | None = None) -> dict:
    incluidos = 0
    for gestor in plano.gestores:
        if gestor.get("id") and gestor["Situação"] == "Será incluído":
            adicionar_gestor(gestor["id"], gestor["Papel"], gestor["Peso"], usuario, database_url)
            incluidos += 1
    for ano, meta in plano.metas.items():
        definir_meta_mensal(ano, meta, usuario, database_url, motivo=MOTIVO)
    return {"gestores": incluidos, "metas": len(plano.metas)}


__all__ = ["PlanoTarget", "executar_target", "ler_aba_target", "planejar_target"]
