"""Catálogo de produtos da CN sobre os Cadastros Mestres (ciclo 0.4).

A CN escolhe um *produto de linha* (ex.: BODY BSUV); o produto pertence a
um *programa* (a "família" da CN: GM BSUV, GM PKP, VW...) e, em geral, a
uma *linha* (GM GEM-20M). Antes, essa lista ficava em ``cn_referencias``
(regravada por inteiro, sem histórico); agora fica em ``md_programas``,
``md_produtos`` e ``md_linhas``, com auditoria e desativação em vez de
exclusão. ``cn_referencias`` permanece no banco, congelada.

O formato de troca com as telas da CN continua o mesmo: tuplas
``(familia, descricao, codigo_linha)``.
"""

from __future__ import annotations

from typing import Any, Iterable

from sqlalchemy import select

from core.text_utils import normalizar_codigo
from database.master_data import (
    CADASTROS,
    alterar_registro_conexao,
    alterar_situacao_conexao,
    codigo_a_partir_do_nome,
    codigo_livre_conexao,
    inserir_registro_conexao,
)

FAMILIA_GLOBAL = "Todas as famílias"
# Texto histórico usado como "código da linha" do produto GERAL.
LINHA_GLOBAL = "afeta todas as familias"


def _chave_linha(codigo_linha: str) -> str:
    try:
        return normalizar_codigo(codigo_a_partir_do_nome(codigo_linha))
    except ValueError:  # texto sem nenhum caractere aproveitável
        return ""


def _e_linha_global(codigo_linha: str) -> bool:
    """Sem linha física: vazio, texto inaproveitável ou o marcador do GERAL."""
    chave = _chave_linha(str(codigo_linha or "").strip())
    return not chave or chave == _chave_linha(LINHA_GLOBAL)


def _tabelas():
    return (
        CADASTROS["programas"].tabela,
        CADASTROS["produtos"].tabela,
        CADASTROS["linhas"].tabela,
    )


def carregar_catalogo_conexao(conexao: Any) -> list[dict[str, str]]:
    """Produtos ativos como ``{familia, descricao, codigo_linha}``."""
    programas, produtos, linhas = _tabelas()
    consulta = (
        select(
            programas.c.descricao.label("familia"),
            produtos.c.descricao.label("descricao"),
            linhas.c.codigo.label("codigo_linha"),
        )
        .select_from(
            produtos.join(programas, produtos.c.programa_id == programas.c.id)
            .outerjoin(linhas, produtos.c.linha_id == linhas.c.id)
        )
        .where(produtos.c.ativo.is_(True))
        .order_by(programas.c.descricao, produtos.c.descricao)
    )
    resultado = []
    for linha in conexao.execute(consulta).mappings():
        codigo_linha = linha["codigo_linha"] or (
            LINHA_GLOBAL if linha["familia"] == FAMILIA_GLOBAL else ""
        )
        resultado.append({
            "familia": linha["familia"],
            "descricao": linha["descricao"],
            "codigo_linha": codigo_linha,
        })
    return resultado


def _por_nome(conexao: Any, tabela) -> dict[str, Any]:
    return {
        str(linha.descricao).casefold(): linha
        for linha in conexao.execute(select(tabela)).all()
    }


def _garantir_programa(conexao, familia, cache, usuario, motivo, tipo) -> int:
    existente = cache.get(familia.casefold())
    if existente is not None:
        if not existente.ativo:
            alterar_situacao_conexao(conexao, "programas", existente.id, True,
                                     usuario, motivo=motivo)
        return existente.id
    codigo = codigo_livre_conexao(conexao, "programas", codigo_a_partir_do_nome(familia))
    novo_id = inserir_registro_conexao(
        conexao, "programas", codigo, familia, {}, usuario, motivo=motivo, tipo=tipo
    )
    programas = CADASTROS["programas"].tabela
    cache[familia.casefold()] = conexao.execute(
        select(programas).where(programas.c.id == novo_id)
    ).one()
    return novo_id


def _garantir_linha(conexao, codigo_linha, usuario, motivo, tipo) -> int | None:
    if _e_linha_global(codigo_linha):
        return None
    linhas = CADASTROS["linhas"].tabela
    codigo = codigo_a_partir_do_nome(codigo_linha)
    existente = conexao.execute(
        select(linhas.c.id).where(linhas.c.codigo_chave == normalizar_codigo(codigo))
    ).scalar_one_or_none()
    if existente is not None:
        # Linha inativa continua podendo ser referenciada pelo produto existente.
        return existente
    return inserir_registro_conexao(
        conexao, "linhas", codigo, str(codigo_linha).strip(), {}, usuario,
        motivo=motivo, tipo=tipo,
    )


def sincronizar_catalogo_conexao(
    conexao: Any,
    itens: Iterable[tuple[str, str, str]],
    usuario: str,
    motivo: str,
    *,
    desativar_ausentes: bool,
    tipo: str = "CRIAÇÃO",
) -> None:
    """Faz os cadastros refletirem a lista ``(familia, descricao, codigo_linha)``.

    Cria programas, linhas e produtos que faltam; atualiza a linha de
    produtos existentes; reativa produtos que voltaram à lista e, se
    ``desativar_ausentes``, desativa os que saíram. Nada é apagado.
    """
    programas, produtos, _ = _tabelas()
    cache_programas = _por_nome(conexao, programas)
    presentes: set[tuple[int, str]] = set()
    for familia, descricao, codigo_linha in itens:
        familia, descricao = str(familia).strip(), str(descricao).strip()
        if not familia or not descricao:
            continue
        programa_id = _garantir_programa(
            conexao, familia, cache_programas, usuario, motivo, tipo
        )
        linha_id = _garantir_linha(conexao, codigo_linha, usuario, motivo, tipo)
        presentes.add((programa_id, descricao.casefold()))
        existente = conexao.execute(
            select(produtos).where(produtos.c.programa_id == programa_id)
        ).all()
        produto = next(
            (p for p in existente if str(p.descricao).casefold() == descricao.casefold()),
            None,
        )
        if produto is None:
            codigo = codigo_livre_conexao(
                conexao, "produtos", codigo_a_partir_do_nome(descricao)
            )
            inserir_registro_conexao(
                conexao, "produtos", codigo, descricao,
                {"programa_id": programa_id, "linha_id": linha_id},
                usuario, motivo=motivo, tipo=tipo,
            )
            continue
        if not produto.ativo:
            alterar_situacao_conexao(conexao, "produtos", produto.id, True,
                                     usuario, motivo=motivo)
        alterar_registro_conexao(
            conexao, "produtos", produto.id, {"linha_id": linha_id}, usuario,
            motivo=motivo,
        )
    if not desativar_ausentes:
        return
    for produto in conexao.execute(
        select(produtos).where(produtos.c.ativo.is_(True))
    ).all():
        if (produto.programa_id, str(produto.descricao).casefold()) not in presentes:
            alterar_situacao_conexao(conexao, "produtos", produto.id, False,
                                     usuario, motivo=motivo)


def resolver_cadastros_cn(
    conexao: Any, familia: Any, descricao: Any, codigo_linha: Any
) -> dict[str, int | None]:
    """ids de programa, produto e linha correspondentes aos textos da CN."""
    programas, produtos, linhas = _tabelas()
    familia = str(familia or "").strip()
    descricao = str(descricao or "").strip()
    programa_id = next(
        (
            linha.id
            for linha in conexao.execute(select(programas.c.id, programas.c.descricao))
            if str(linha.descricao).casefold() == familia.casefold()
        ),
        None,
    ) if familia else None
    produto = None
    if programa_id is not None and descricao:
        produto = next(
            (
                linha
                for linha in conexao.execute(
                    select(produtos.c.id, produtos.c.descricao, produtos.c.linha_id)
                    .where(produtos.c.programa_id == programa_id)
                )
                if str(linha.descricao).casefold() == descricao.casefold()
            ),
            None,
        )
    linha_id = None
    if not _e_linha_global(str(codigo_linha or "")):
        linha_id = conexao.execute(
            select(linhas.c.id).where(
                linhas.c.codigo_chave == _chave_linha(str(codigo_linha))
            )
        ).scalar_one_or_none()
    elif produto is not None:
        linha_id = produto.linha_id
    return {
        "programa_id": programa_id,
        "produto_id": produto.id if produto is not None else None,
        "linha_id": linha_id,
    }


__all__ = [
    "FAMILIA_GLOBAL",
    "LINHA_GLOBAL",
    "carregar_catalogo_conexao",
    "resolver_cadastros_cn",
    "sincronizar_catalogo_conexao",
]
