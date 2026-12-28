"""Matriz de MSA (aba "MSA" da Calibração) — ciclos M1 e M3.

Cada **item** é uma linha da matriz: um tipo de estudo de um equipamento num
sistema de medição (o mesmo equipamento aparece em mais de uma área), com o
nº ASM da planilha. Cada **estudo** é uma realização desse item (data,
relatório, resultado); o último estudo ativo define o próximo vencimento.
Nada calculado é gravado: próximo estudo e situação vêm de
``core.msa_calculo`` com a periodicidade do tipo (5 anos por padrão,
editável).

Estudos vindos da matriz entram com origem MATRIZ, aprovados e sem
medições; os calculados pelo sistema (F01/F04/F05, ``lancar_estudo``)
entram com origem SISTEMA, as medições em ``medicoes_json`` e os números
do cálculo em ``numeros_json``.
Alterar exige motivo; nada é apagado e tudo vai para a auditoria (módulo
CALIBRAÇÃO).
"""

from __future__ import annotations

from datetime import date, datetime
import json
from typing import Any, Mapping

import pandas as pd
from sqlalchemy import (
    Boolean,
    Column,
    Date,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Table,
    Text,
    func,
    insert,
    select,
    update,
)

from core.auth import TAMANHO_MINIMO_MOTIVO, exigir_permissao, validar_motivo
from core.msa_calculo import (
    ANOS_PADRAO,
    APROVADO,
    DECISAO_QUALIDADE,
    PENDENTE,
    RESULTADOS,
    TIPOS_ESTUDO,
    calcular_estudo,
    proximo_estudo,
    resumo_estudo,
    situacao,
    tipo_estudo,
    validar_anos,
)
from core.text_utils import normalizar_codigo
from core.time_utils import agora_utc
from database.audit_store import MODULO_CALIBRACAO, auditoria, registrar_alteracao_conexao
from database.calibration_store import equipamentos as _equipamentos_cal
from database.engine import inicializar_esquema, metadata, obter_engine
from database.msa_import import (
    LinhaMatriz,
    equipamento_limpo,
    ler_matriz,
    relatorio_limpo,
    texto_limpo,
)

PERMISSAO_VER = "msa.ver"
PERMISSAO_EDITAR = "msa.editar"
PERMISSAO_IMPORTAR = "msa.importar"
ENTIDADE = "MSA"
ORIGEM_MATRIZ = "MATRIZ"      # carga da planilha "2- SIQ MSA"
ORIGEM_EXTERNO = "EXTERNO"    # estudo feito fora (Minitab ou formulário) e registrado aqui
ORIGEM_SISTEMA = "SISTEMA"    # calculado pelo SGQ
_ROTULOS = {"equipamento": "Equipamento", "descricao": "Descrição", "tipo": "Estudo",
            "sistema": "Sistema de medição", "observacao": "Observação", "ativo": "Situação"}

itens = Table(
    "qa_msa_itens",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("asm", Integer, nullable=False, unique=True),
    Column("equipamento", String(120), nullable=False, default=""),
    Column("equipamento_normalizado", String(120), nullable=False, default=""),
    Column("descricao", String(120), nullable=False),
    Column("tipo", String(20), nullable=False),
    Column("sistema", String(200), nullable=False),
    Column("observacao", Text, nullable=False, default=""),
    Column("ativo", Boolean, nullable=False, default=True),
    Column("criado_em", DateTime(timezone=True), nullable=False),
    Column("criado_por", String(320), nullable=False),
    Column("atualizado_em", DateTime(timezone=True), nullable=False),
    Column("atualizado_por", String(320), nullable=False),
)

estudos = Table(
    "qa_msa_estudos",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("item_id", Integer, ForeignKey(itens.c.id), nullable=False, index=True),
    Column("data_estudo", Date, nullable=False),
    Column("relatorio", String(40), nullable=False, default=""),
    Column("resultado", String(20), nullable=False),
    Column("origem", String(20), nullable=False),
    Column("numeros_json", Text, nullable=False, default="{}"),   # %GRR, ndc, Kappa…
    Column("medicoes_json", Text, nullable=False, default="{}"),  # leituras digitadas
    Column("observacao", Text, nullable=False, default=""),
    Column("ativo", Boolean, nullable=False, default=True),
    Column("criado_em", DateTime(timezone=True), nullable=False),
    Column("criado_por", String(320), nullable=False),
)

periodicidades = Table(
    "qa_msa_periodicidade",
    metadata,
    Column("tipo", String(20), primary_key=True),
    Column("anos", Integer, nullable=False),
    Column("atualizado_em", DateTime(timezone=True), nullable=False),
    Column("atualizado_por", String(320), nullable=False),
)


# ---------------------------------------------------------------------------
# Validação
# ---------------------------------------------------------------------------


def _data(valor: Any, rotulo: str = "a data do estudo") -> date:
    if isinstance(valor, datetime):
        valor = valor.date()
    if not isinstance(valor, date):
        raise ValueError(f"Informe {rotulo}.")
    if valor > date.today():
        raise ValueError("A data do estudo não pode ser futura.")
    return valor


def _campos_item(dados: Mapping[str, Any]) -> dict[str, Any]:
    descricao = texto_limpo(dados.get("descricao"), 120).upper()
    sistema = texto_limpo(dados.get("sistema"), 200).upper()
    if len(descricao) < 2:
        raise ValueError("Informe a descrição do equipamento (ex.: MICRÔMETRO, VISUAL).")
    if len(sistema) < 2:
        raise ValueError("Informe o sistema de medição (área ou processo).")
    equipamento = equipamento_limpo(dados.get("equipamento"))
    return {
        "equipamento": equipamento,
        "equipamento_normalizado": normalizar_codigo(equipamento),
        "descricao": descricao,
        "tipo": tipo_estudo(dados.get("tipo")),
        "sistema": sistema,
        "observacao": str(dados.get("observacao") or "").strip()[:2000],
    }


def _resultado(valor: Any) -> str:
    texto = str(valor or "").strip().upper()
    if texto not in RESULTADOS:
        raise ValueError("Escolha o resultado do estudo (aprovado ou reprovado).")
    return texto


def _auditar(conexao, usuario, asm, campo, antigo, novo, tipo="EDIÇÃO", motivo=""):
    registrar_alteracao_conexao(
        conexao, usuario=usuario, modulo=MODULO_CALIBRACAO, entidade_tipo=ENTIDADE,
        entidade_id=f"ASM-{asm}", campo=campo, valor_antigo=antigo, valor_novo=novo,
        tipo_alteracao=tipo, motivo=motivo,
    )


def _item(conexao, item_id: int):
    linha = conexao.execute(select(itens).where(itens.c.id == int(item_id))).mappings().first()
    if linha is None:
        raise ValueError("Item da matriz não encontrado.")
    return linha


def _proximo_asm(conexao) -> int:
    return int(conexao.execute(select(func.coalesce(func.max(itens.c.asm), 0))).scalar()) + 1


def _inserir_estudo(conexao, item_id: int, data: date, relatorio: str, resultado: str,
                    origem: str, ator: str, agora, observacao: str = "", *,
                    numeros_json: str = "{}", medicoes_json: str = "{}") -> int:
    return int(conexao.execute(insert(estudos).values(
        item_id=item_id, data_estudo=data, relatorio=relatorio, resultado=resultado,
        origem=origem, numeros_json=numeros_json, medicoes_json=medicoes_json,
        observacao=observacao, ativo=True, criado_em=agora, criado_por=ator,
    )).inserted_primary_key[0])


# ---------------------------------------------------------------------------
# Escrita: itens
# ---------------------------------------------------------------------------


def criar_item(dados: Mapping[str, Any], usuario: str, database_url: str | None = None) -> int:
    """Novo item na matriz; recebe o próximo nº ASM. Retorna o nº ASM."""
    campos = _campos_item(dados)
    inicializar_esquema(database_url)
    with obter_engine(database_url).begin() as conexao:
        ator = exigir_permissao(conexao, usuario, PERMISSAO_EDITAR)
        asm, agora = _proximo_asm(conexao), agora_utc()
        conexao.execute(insert(itens).values(
            asm=asm, **campos, ativo=True, criado_em=agora, criado_por=ator["email"],
            atualizado_em=agora, atualizado_por=ator["email"]))
        _auditar(conexao, ator["email"], asm, "Item", "",
                 f"{campos['tipo']} — {campos['equipamento'] or campos['descricao']} — "
                 f"{campos['sistema']}", "CRIAÇÃO")
        return asm


def atualizar_item(item_id: int, dados: Mapping[str, Any], usuario: str,
                   database_url: str | None = None, *, motivo: str) -> int:
    """Corrige o item. Retorna quantos campos mudaram."""
    motivo = validar_motivo(motivo)
    inicializar_esquema(database_url)
    with obter_engine(database_url).begin() as conexao:
        ator = exigir_permissao(conexao, usuario, PERMISSAO_EDITAR)
        atual = _item(conexao, item_id)
        if not atual["ativo"]:
            raise ValueError("Item inativo: reative antes de corrigir.")
        campos = _campos_item({**dict(atual), **dados})
        mudancas = {c: v for c, v in campos.items() if atual[c] != v}
        if mudancas:
            conexao.execute(update(itens).where(itens.c.id == atual["id"]).values(
                **mudancas, atualizado_em=agora_utc(), atualizado_por=ator["email"]))
            for campo, novo in mudancas.items():
                if campo in _ROTULOS:
                    _auditar(conexao, ator["email"], atual["asm"], _ROTULOS[campo],
                             atual[campo], novo, motivo=motivo)
        return len([c for c in mudancas if c in _ROTULOS])


def mudar_situacao_item(item_id: int, ativo: bool, usuario: str,
                        database_url: str | None = None, *, motivo: str) -> None:
    """Inativa (sai da matriz e dos vencimentos) ou reativa um item."""
    motivo = validar_motivo(motivo)
    inicializar_esquema(database_url)
    with obter_engine(database_url).begin() as conexao:
        ator = exigir_permissao(conexao, usuario, PERMISSAO_EDITAR)
        atual = _item(conexao, item_id)
        if bool(atual["ativo"]) == bool(ativo):
            raise ValueError("O item já está " + ("ativo." if ativo else "inativo."))
        conexao.execute(update(itens).where(itens.c.id == atual["id"]).values(
            ativo=bool(ativo), atualizado_em=agora_utc(), atualizado_por=ator["email"]))
        _auditar(conexao, ator["email"], atual["asm"], _ROTULOS["ativo"],
                 "inativo" if ativo else "ativo", "ativo" if ativo else "inativo",
                 "REATIVAÇÃO" if ativo else "INATIVAÇÃO", motivo)


# ---------------------------------------------------------------------------
# Escrita: estudos
# ---------------------------------------------------------------------------


def registrar_estudo(item_id: int, dados: Mapping[str, Any], usuario: str,
                     database_url: str | None = None) -> int:
    """Registra um estudo feito fora do sistema (Minitab ou formulário):
    data, nº do relatório e resultado. Retorna o id do estudo."""
    data = _data(dados.get("data"))
    relatorio = relatorio_limpo(dados.get("relatorio"))
    if not relatorio:
        raise ValueError("Informe o nº do relatório do estudo.")
    resultado = _resultado(dados.get("resultado"))
    observacao = str(dados.get("observacao") or "").strip()[:2000]
    inicializar_esquema(database_url)
    with obter_engine(database_url).begin() as conexao:
        ator = exigir_permissao(conexao, usuario, PERMISSAO_EDITAR)
        item = _item(conexao, item_id)
        if not item["ativo"]:
            raise ValueError("Item inativo: reative antes de registrar estudo.")
        estudo_id = _inserir_estudo(conexao, item["id"], data, relatorio, resultado,
                                    ORIGEM_EXTERNO, ator["email"], agora_utc(), observacao)
        _auditar(conexao, ator["email"], item["asm"], "Estudo", "",
                 f"{data:%d/%m/%Y} — relatório {relatorio} — {resultado.lower()}", "CRIAÇÃO")
        return estudo_id


def lancar_estudo(item_id: int, dados: Mapping[str, Any], usuario: str,
                  database_url: str | None = None) -> dict[str, Any]:
    """Estudo calculado pelo SGQ (origem SISTEMA). ``dados``: ``data``,
    ``relatorio``, ``observacao``, ``entrada`` (as medições, ver
    ``calcular_estudo``) e ``decisao`` (estabilidade: APROVADO/REPROVADO da
    Autoridade da Qualidade). O cálculo é refeito aqui, nunca vem da tela.
    Decisão manual (estabilidade, matriz de risco) exige justificativa na
    observação. Retorna ``{"id", "resultado", "resumo"}``."""
    data = _data(dados.get("data"))
    relatorio = relatorio_limpo(dados.get("relatorio"))
    if not relatorio:
        raise ValueError("Informe o nº do relatório do estudo.")
    observacao = str(dados.get("observacao") or "").strip()[:2000]
    entrada = dados.get("entrada") or {}
    try:
        medicoes_json = json.dumps(entrada, ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError):
        raise ValueError("Medições inválidas: use só números.") from None
    inicializar_esquema(database_url)
    with obter_engine(database_url).begin() as conexao:
        ator = exigir_permissao(conexao, usuario, PERMISSAO_EDITAR)
        item = _item(conexao, item_id)
        if not item["ativo"]:
            raise ValueError("Item inativo: reative antes de lançar estudo.")
        numeros = calcular_estudo(item["tipo"], entrada).como_dict()
        resultado = numeros["resultado"]
        manual = resultado == DECISAO_QUALIDADE or bool(numeros.get("decisao_manual"))
        if resultado == PENDENTE:
            raise ValueError(numeros["conclusao"])
        if resultado == DECISAO_QUALIDADE:
            resultado = _resultado(dados.get("decisao"))
            numeros["decisao_qualidade"] = resultado
        if manual and len(observacao) < TAMANHO_MINIMO_MOTIVO:
            raise ValueError("Decisão manual: escreva a justificativa na observação "
                             f"(mínimo {TAMANHO_MINIMO_MOTIVO} caracteres).")
        resumo = resumo_estudo(item["tipo"], numeros)
        estudo_id = _inserir_estudo(
            conexao, item["id"], data, relatorio, resultado, ORIGEM_SISTEMA, ator["email"],
            agora_utc(), observacao, medicoes_json=medicoes_json,
            numeros_json=json.dumps(numeros, ensure_ascii=False))
        _auditar(conexao, ator["email"], item["asm"], "Estudo", "",
                 f"{data:%d/%m/%Y} — relatório {relatorio} — {resultado.lower()} "
                 f"(calculado no sistema: {resumo})", "CRIAÇÃO")
        return {"id": estudo_id, "resultado": resultado, "resumo": resumo}


def anular_estudo(estudo_id: int, usuario: str, database_url: str | None = None, *,
                  motivo: str) -> None:
    """Anula um estudo lançado errado (fica no histórico, fora do vencimento)."""
    motivo = validar_motivo(motivo)
    inicializar_esquema(database_url)
    with obter_engine(database_url).begin() as conexao:
        ator = exigir_permissao(conexao, usuario, PERMISSAO_EDITAR)
        estudo = conexao.execute(select(estudos).where(estudos.c.id == int(estudo_id))
                                 ).mappings().first()
        if estudo is None:
            raise ValueError("Estudo não encontrado.")
        if not estudo["ativo"]:
            raise ValueError("O estudo já está anulado.")
        item = _item(conexao, estudo["item_id"])
        conexao.execute(update(estudos).where(estudos.c.id == estudo["id"]).values(ativo=False))
        _auditar(conexao, ator["email"], item["asm"], "Estudo",
                 f"{estudo['data_estudo']:%d/%m/%Y} — relatório {estudo['relatorio'] or '—'}",
                 "anulado", "ANULAÇÃO", motivo)


# ---------------------------------------------------------------------------
# Periodicidade por tipo de estudo
# ---------------------------------------------------------------------------


def _periodicidade(conexao) -> dict[str, int]:
    gravadas = {linha.tipo: int(linha.anos) for linha in conexao.execute(select(periodicidades))}
    return {tipo: gravadas.get(tipo, ANOS_PADRAO) for tipo in TIPOS_ESTUDO}


def carregar_periodicidade(usuario: str, database_url: str | None = None) -> dict[str, int]:
    inicializar_esquema(database_url)
    with obter_engine(database_url).connect() as conexao:
        exigir_permissao(conexao, usuario, PERMISSAO_VER)
        return _periodicidade(conexao)


def definir_periodicidade(tipo: Any, anos: Any, usuario: str, database_url: str | None = None,
                          *, motivo: str) -> bool:
    """Muda a periodicidade de um tipo de estudo. Retorna se mudou."""
    tipo, anos, motivo = tipo_estudo(tipo), validar_anos(anos), validar_motivo(motivo)
    inicializar_esquema(database_url)
    with obter_engine(database_url).begin() as conexao:
        ator = exigir_permissao(conexao, usuario, PERMISSAO_EDITAR)
        atual = _periodicidade(conexao)[tipo]
        if atual == anos:
            return False
        valores = dict(anos=anos, atualizado_em=agora_utc(), atualizado_por=ator["email"])
        existe = conexao.execute(select(periodicidades.c.tipo)
                                 .where(periodicidades.c.tipo == tipo)).first()
        if existe:
            conexao.execute(update(periodicidades).where(periodicidades.c.tipo == tipo)
                            .values(**valores))
        else:
            conexao.execute(insert(periodicidades).values(tipo=tipo, **valores))
        registrar_alteracao_conexao(
            conexao, usuario=ator["email"], modulo=MODULO_CALIBRACAO, entidade_tipo=ENTIDADE,
            entidade_id=f"PERIODICIDADE-{tipo}", campo="Periodicidade (anos)",
            valor_antigo=atual, valor_novo=anos, motivo=motivo)
        return True


# ---------------------------------------------------------------------------
# Importação da matriz
# ---------------------------------------------------------------------------


def importar_matriz(conteudo: bytes, arquivo: str, usuario: str,
                    database_url: str | None = None) -> dict[str, int]:
    """Carga (ou recarga) da planilha "2- SIQ MSA". O nº ASM liga a linha ao
    item: item novo → cadastra com o estudo da matriz; item existente →
    corrige o que mudou e acrescenta o estudo se a data for nova."""
    linhas = ler_matriz(conteudo)
    arquivo = texto_limpo(arquivo, 200)
    motivo = f"Importação da matriz {arquivo}".strip()
    inicializar_esquema(database_url)
    with obter_engine(database_url).begin() as conexao:
        ator = exigir_permissao(conexao, usuario, PERMISSAO_IMPORTAR)["email"]
        existentes = {linha["asm"]: linha for linha in
                      conexao.execute(select(itens)).mappings()}
        datas: dict[int, dict[date, Any]] = {}
        for estudo in conexao.execute(select(estudos).where(estudos.c.ativo.is_(True))).mappings():
            datas.setdefault(estudo["item_id"], {})[estudo["data_estudo"]] = estudo
        agora = agora_utc()
        contagem = {"novos": 0, "atualizados": 0, "inalterados": 0, "estudos": 0}
        for linha in linhas:
            campos = _campos_da_linha(linha)
            atual = existentes.get(linha.asm)
            if atual is None:
                item_id = int(conexao.execute(insert(itens).values(
                    asm=linha.asm, **campos, observacao="", ativo=True, criado_em=agora,
                    criado_por=ator, atualizado_em=agora, atualizado_por=ator,
                )).inserted_primary_key[0])
                _inserir_estudo(conexao, item_id, linha.data, linha.relatorio, APROVADO,
                                ORIGEM_MATRIZ, ator, agora)
                contagem["novos"] += 1
                contagem["estudos"] += 1
                continue
            mudou = _atualizar_da_matriz(conexao, atual, campos, ator, agora, motivo)
            do_item = datas.get(atual["id"], {})
            existente = do_item.get(linha.data)
            if existente is None:
                _inserir_estudo(conexao, atual["id"], linha.data, linha.relatorio, APROVADO,
                                ORIGEM_MATRIZ, ator, agora)
                _auditar(conexao, ator, linha.asm, "Estudo", "",
                         f"{linha.data:%d/%m/%Y} — relatório {linha.relatorio or '—'}",
                         "IMPORTAÇÃO", motivo)
                contagem["estudos"] += 1
                mudou = True
            elif existente["origem"] == ORIGEM_MATRIZ and existente["relatorio"] != linha.relatorio:
                conexao.execute(update(estudos).where(estudos.c.id == existente["id"])
                                .values(relatorio=linha.relatorio))
                _auditar(conexao, ator, linha.asm, f"Relatório do estudo {linha.data:%d/%m/%Y}",
                         existente["relatorio"], linha.relatorio, motivo=motivo)
                mudou = True
            contagem["atualizados" if mudou else "inalterados"] += 1
        if contagem["novos"] or contagem["estudos"] or contagem["atualizados"]:
            _auditar(conexao, ator, "MATRIZ", "Importação", "",
                     f"{contagem['novos']} item(ns) novo(s), {contagem['atualizados']} "
                     f"atualizado(s), {contagem['estudos']} estudo(s) — {arquivo}", "IMPORTAÇÃO")
        return contagem


def _campos_da_linha(linha: LinhaMatriz) -> dict[str, Any]:
    return {"equipamento": linha.equipamento,
            "equipamento_normalizado": normalizar_codigo(linha.equipamento),
            "descricao": linha.descricao, "tipo": linha.tipo, "sistema": linha.sistema}


def _atualizar_da_matriz(conexao, atual, campos, ator, agora, motivo) -> bool:
    mudancas = {c: v for c, v in campos.items() if atual[c] != v}
    if not mudancas:
        return False
    conexao.execute(update(itens).where(itens.c.id == atual["id"]).values(
        **mudancas, atualizado_em=agora, atualizado_por=ator))
    for campo, novo in mudancas.items():
        if campo in _ROTULOS:
            _auditar(conexao, ator, atual["asm"], _ROTULOS[campo], atual[campo], novo,
                     motivo=motivo)
    return True


# ---------------------------------------------------------------------------
# Leitura
# ---------------------------------------------------------------------------

COLUNAS_MATRIZ = ("id", "ASM", "Equipamento", "Descrição", "Estudo", "Sistema de medição",
                  "Último estudo", "Relatório", "Resultado", "Próximo estudo", "Situação",
                  "Na calibração", "Ativo")


def carregar_matriz(usuario: str, database_url: str | None = None,
                    hoje: date | None = None) -> pd.DataFrame:
    """Matriz com o último estudo ativo de cada item, o próximo vencimento e
    a situação. ``Na calibração``: o equipamento está no cadastro de
    calibração (mesmo código, sem espaços e hífens)."""
    hoje = hoje or date.today()
    inicializar_esquema(database_url)
    with obter_engine(database_url).connect() as conexao:
        exigir_permissao(conexao, usuario, PERMISSAO_VER)
        anos = _periodicidade(conexao)
        lista = conexao.execute(select(itens).order_by(itens.c.asm)).mappings().all()
        ultimos: dict[int, Any] = {}
        for estudo in conexao.execute(
                select(estudos).where(estudos.c.ativo.is_(True))
                .order_by(estudos.c.data_estudo, estudos.c.id)).mappings():
            ultimos[estudo["item_id"]] = estudo  # ordenado: fica o mais recente
        na_calibracao = set(conexao.execute(
            select(_equipamentos_cal.c.codigo_normalizado)).scalars())
    linhas = []
    for item in lista:
        ultimo = ultimos.get(item["id"])
        data = ultimo["data_estudo"] if ultimo else None
        resultado = ultimo["resultado"] if ultimo else ""
        proximo = proximo_estudo(data, anos[item["tipo"]]) if item["tipo"] in anos else None
        linhas.append({
            "id": item["id"], "ASM": item["asm"], "Equipamento": item["equipamento"],
            "Descrição": item["descricao"], "Estudo": item["tipo"],
            "Sistema de medição": item["sistema"], "Último estudo": data,
            "Relatório": ultimo["relatorio"] if ultimo else "",
            "Resultado": resultado.capitalize(), "Próximo estudo": proximo,
            "Situação": situacao(proximo, hoje, resultado or APROVADO),
            "Na calibração": bool(item["equipamento_normalizado"]
                                  and item["equipamento_normalizado"] in na_calibracao),
            "Ativo": bool(item["ativo"]),
        })
    return pd.DataFrame(linhas, columns=list(COLUNAS_MATRIZ))


def carregar_item(item_id: int, usuario: str, database_url: str | None = None) -> dict[str, Any]:
    """Item com todos os estudos (anulados também), do mais recente ao mais antigo."""
    inicializar_esquema(database_url)
    with obter_engine(database_url).connect() as conexao:
        exigir_permissao(conexao, usuario, PERMISSAO_VER)
        item = dict(_item(conexao, item_id))
        lista = conexao.execute(
            select(estudos).where(estudos.c.item_id == item["id"])
            .order_by(estudos.c.data_estudo.desc(), estudos.c.id.desc())).mappings().all()
    item["estudos"] = [{**dict(e), "numeros": json.loads(e["numeros_json"] or "{}"),
                        "medicoes": json.loads(e["medicoes_json"] or "{}")} for e in lista]
    return item


def versao_msa(database_url: str | None = None) -> tuple:
    inicializar_esquema(database_url)
    with obter_engine(database_url).connect() as conexao:
        return tuple(conexao.execute(select(
            select(func.max(auditoria.c.id)).scalar_subquery(),
            select(func.count()).select_from(itens).scalar_subquery(),
            select(func.count()).select_from(estudos).scalar_subquery(),
            # "Na calibração" muda com o cadastro de equipamentos
            select(func.count()).select_from(_equipamentos_cal).scalar_subquery(),
        )).one())


__all__ = [
    "COLUNAS_MATRIZ", "ORIGEM_EXTERNO", "ORIGEM_MATRIZ", "ORIGEM_SISTEMA", "PERMISSAO_EDITAR",
    "PERMISSAO_IMPORTAR", "PERMISSAO_VER", "anular_estudo", "atualizar_item",
    "carregar_item", "carregar_matriz", "carregar_periodicidade", "criar_item",
    "definir_periodicidade", "importar_matriz", "lancar_estudo", "mudar_situacao_item",
    "registrar_estudo",
    "versao_msa",
]
