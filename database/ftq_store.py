"""FTQ (First Time Quality) — registros de defeitos detectados no teste.

Fonte: exportação do sistema de teste/MES (planilha com JIT, LINHA, POSTO,
PN CLIENTE, LANÇAMENTO FTQ, LOCAL, DEFEITO, CONECTOR, CAV. 1, CAV. 2,
QUEM REGISTROU, QUEM ERROU, TURNO, OCORRIDO). É dado de outro sistema:
importado (recorrente, com deduplicação), nunca redigitado.

Pontos do desenho (validados com a planilha de nov/2026):
- LINHA da exportação é o PRODUTO (ex.: "GEM BODY") → ``produto_id``; a
  linha física vem do produto;
- o código do posto se repete entre linhas → posto identificado por
  linha + posto (criado no cadastro de Postos quando a linha é conhecida);
- TURNO 0 = não identificado → turno deduzido pelo horário (1º turno
  05:30–15:18, 2º turno 15:18 em diante — informado pelo usuário) e
  marcado como inferido;
- CAV. "13-746,A," = cavidade 13, circuito 746, variante A (premissa);
- "aliases": cada correção feita no saneamento (ex.: "GEM BODY" = produto
  X; "MICHELLE PEREIRA" = matrícula Y) vale para as importações seguintes;
- registros com pendência entram mesmo assim, marcados PENDENTE.

Datas/horas ficam no horário local da fábrica (como vêm da exportação).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, time
import hashlib
from typing import Any, BinaryIO, Iterable
from io import BytesIO

import pandas as pd
from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Table,
    UniqueConstraint,
    delete,
    func,
    insert,
    or_,
    select,
    update,
)

from core.auth import exigir_permissao
from core.text_utils import chave_coluna, normalizar_codigo
from core.time_utils import agora_utc
from database.audit_store import (
    MODULO_QUALIDADE,
    montar_alteracao,
    registrar_alteracoes_em_lote,
    registrar_evento_conexao,
)
from core.dashboard_imports import reparar_estilos_xlsx
from database.colaboradores_sync import chave_nome
from database.engine import inicializar_esquema, metadata, migracao, obter_engine
from database.master_data import (
    CADASTROS,
    codigo_a_partir_do_nome,
    codigo_livre_conexao,
    inserir_registro_conexao,
)


PERMISSAO_VER = "ftq.ver"
PERMISSAO_IMPORTAR = "ftq.importar"
PERMISSAO_SANEAR = "ftq.sanear"
PERMISSAO_OPERADOR = "ftq.ver_operador"  # nomes de quem errou (LGPD)
ENTIDADE = "FTQ"

TIPOS_ALIAS = ("PRODUTO", "DEFEITO", "OPERADOR", "PN")
PENDENCIA_PRODUTO = "produto"
PENDENCIA_POSTO = "posto"
PENDENCIA_DEFEITO = "defeito"
PENDENCIA_OPERADOR = "operador"
PENDENCIA_TEMPO = "tempo negativo"
STATUS_COMPLETO = "COMPLETO"
STATUS_PENDENTE = "PENDENTE"
# Equivalência com alvo 0 = "não identificável": o texto deixa de gerar
# pendência (o registro continua contando, só sem o vínculo).
IGNORADO = 0
TIPOS_IGNORAVEIS = ("PRODUTO", "DEFEITO", "OPERADOR")
_VAZIOS = {"", "-", "--", "0", "NAN", "NONE", "NAT", "NA", "N/A"}

_PRODUTOS = CADASTROS["produtos"].tabela
_LINHAS = CADASTROS["linhas"].tabela
_POSTOS = CADASTROS["postos"].tabela
_PNS = CADASTROS["part_numbers"].tabela
_DEFEITOS = CADASTROS["defeitos"].tabela
_TURNOS = CADASTROS["turnos"].tabela
_COLABORADORES = CADASTROS["colaboradores"].tabela

registros = Table(
    "ftq_registros",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("hash", String(64), nullable=False, unique=True),
    Column("jit", String(40), nullable=False),
    Column("produto_id", Integer, ForeignKey(_PRODUTOS.c.id)),
    Column("linha_id", Integer, ForeignKey(_LINHAS.c.id)),
    Column("posto_id", Integer, ForeignKey(_POSTOS.c.id)),
    Column("part_number_id", Integer, ForeignKey(_PNS.c.id)),
    Column("defeito_id", Integer, ForeignKey(_DEFEITOS.c.id)),
    Column("turno_id", Integer, ForeignKey(_TURNOS.c.id)),
    Column("turno_inferido", Boolean, nullable=False, default=False),
    Column("colaborador_erro_id", Integer, ForeignKey(_COLABORADORES.c.id)),
    Column("colaborador_registro_id", Integer, ForeignKey(_COLABORADORES.c.id)),
    # Textos como vieram da exportação (rastreabilidade e saneamento).
    Column("linha_texto", String(120), nullable=False, default=""),
    Column("posto_texto", String(60), nullable=False, default=""),
    Column("pn_cliente_texto", String(60), nullable=False, default=""),
    Column("defeito_texto", String(120), nullable=False, default=""),
    Column("turno_texto", String(10), nullable=False, default=""),
    Column("erro_texto", String(160), nullable=False, default=""),
    Column("registro_texto", String(160), nullable=False, default=""),
    Column("local_deteccao", String(60), nullable=False, default=""),
    Column("conector", String(60), nullable=False, default=""),
    Column("cavidade_1", String(120), nullable=False, default=""),
    Column("cav1_numero", String(20), nullable=False, default=""),
    Column("cav1_circuitos", String(120), nullable=False, default=""),
    Column("cavidade_2", String(120), nullable=False, default=""),
    Column("cav2_numero", String(20), nullable=False, default=""),
    Column("cav2_circuitos", String(120), nullable=False, default=""),
    Column("data_deteccao", DateTime, nullable=False),
    Column("data_ocorrencia", DateTime),
    Column("tempo_deteccao_minutos", Integer),
    Column("pendencias", String(200), nullable=False, default=""),
    Column("status_saneamento", String(20), nullable=False),
    Column("arquivo_origem", String(200), nullable=False, default=""),
    Column("importado_em", DateTime(timezone=True), nullable=False),
    Column("importado_por", String(320), nullable=False),
)
Index("ix_ftq_data", registros.c.data_deteccao)
Index("ix_ftq_status", registros.c.status_saneamento)
Index("ix_ftq_produto_posto", registros.c.produto_id, registros.c.posto_id)

aliases = Table(
    "ftq_aliases",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("tipo", String(20), nullable=False),
    Column("texto_chave", String(200), nullable=False),
    Column("alvo_id", Integer, nullable=False),
    Column("criado_em", DateTime(timezone=True), nullable=False),
    Column("criado_por", String(320), nullable=False),
    UniqueConstraint("tipo", "texto_chave", name="uq_ftq_alias"),
)


# ---------------------------------------------------------------------------
# Turnos (norte do usuário: 1º 05:30–15:18, 2º 15:18 em diante)
# ---------------------------------------------------------------------------

TURNOS_PADRAO = (
    ("T1", "1º turno", time(5, 30), time(15, 18)),
    ("T2", "2º turno", time(15, 18), time(5, 30)),
)


@migracao(
    ordem=60,
    versao="ftq_turnos_padrao_v1",
    descricao="Cria os turnos 1º (05:30–15:18) e 2º (15:18–05:30) se faltarem",
)
def _semear_turnos(conexao: Any) -> None:
    existentes = {
        linha.codigo_chave for linha in conexao.execute(select(_TURNOS.c.codigo_chave))
    }
    for codigo, nome, inicio, fim in TURNOS_PADRAO:
        if normalizar_codigo(codigo) not in existentes:
            inserir_registro_conexao(
                conexao, "turnos", codigo, nome,
                {"hora_inicio": inicio, "hora_fim": fim}, "sistema",
                motivo="Turnos informados pela Qualidade para o FTQ.", tipo="IMPORTAÇÃO",
            )


def turno_do_horario(momento: datetime | None, turnos: Iterable[Any]) -> int | None:
    """id do turno cuja janela contém o horário (janela pode cruzar 0h)."""
    if momento is None:
        return None
    hora = momento.time()
    for turno in turnos:
        inicio, fim = turno.hora_inicio, turno.hora_fim
        if inicio < fim and inicio <= hora < fim:
            return turno.id
        if inicio > fim and (hora >= inicio or hora < fim):
            return turno.id
    return None


# ---------------------------------------------------------------------------
# Parsing (puro)
# ---------------------------------------------------------------------------

_COLUNAS = {
    "jit": "JIT", "linha": "LINHA", "posto": "POSTO", "pn": "PN CLIENTE",
    "deteccao": "LANCAMENTO FTQ", "local": "LOCAL", "defeito": "DEFEITO",
    "conector": "CONECTOR", "cav1": "CAV 1", "cav2": "CAV 2",
    "registrou": "QUEM REGISTROU", "errou": "QUEM ERROU", "turno": "TURNO",
    "ocorrido": "OCORRIDO",
}
_OBRIGATORIAS = ("jit", "linha", "deteccao", "defeito")


def _texto(valor: Any) -> str:
    if valor is None:
        return ""
    try:
        if pd.isna(valor):
            return ""
    except (TypeError, ValueError):
        pass
    texto = " ".join(str(valor).split())
    return texto.removesuffix(".0") if texto.endswith(".0") and texto[:-2].isdigit() else texto


def _vazio(texto: str) -> bool:
    return texto.strip().upper() in _VAZIOS


def _data_hora(valor: Any) -> datetime | None:
    if isinstance(valor, datetime):
        return valor.replace(tzinfo=None, microsecond=0)
    texto = _texto(valor)
    if _vazio(texto):
        return None
    convertido = pd.to_datetime(texto, dayfirst=True, errors="coerce")
    return None if pd.isna(convertido) else convertido.to_pydatetime().replace(microsecond=0)


def separar_cavidade(texto: str) -> tuple[str, str]:
    """'13-746,A,' → ('13', '746A'); '42-6030,B,/6030,C,' → ('42', '6030B/6030C')."""
    texto = _texto(texto)
    if _vazio(texto) or "-" not in texto:
        return "", ""
    numero, resto = texto.split("-", 1)
    circuitos = []
    for parte in resto.split("/"):
        pedacos = [p.strip() for p in parte.split(",")]
        if pedacos and pedacos[0]:
            circuitos.append(pedacos[0] + (pedacos[1] if len(pedacos) > 1 else ""))
    return numero.strip(), "/".join(circuitos)


def hash_registro(jit, conector, cav1, defeito, deteccao: datetime) -> str:
    chave = "|".join([
        _texto(jit), chave_nome(conector), chave_nome(cav1), chave_nome(defeito),
        deteccao.strftime("%Y-%m-%d %H:%M"),
    ])
    return hashlib.sha256(chave.encode("utf-8")).hexdigest()


def diagnosticar_arquivo(conteudo: bytes) -> str | None:
    """Explica por que um arquivo não é um .xlsx legível (None se parece ok)."""
    inicio = conteudo[:8]
    if inicio.startswith(b"PK"):
        return None
    if inicio.startswith(b"\xd0\xcf\x11\xe0"):
        if b"E\x00n\x00c\x00r\x00y\x00p\x00t\x00e\x00d\x00P\x00a\x00c\x00k\x00a\x00g\x00e" \
                in conteudo[:200_000] or b"EncryptedPackage" in conteudo[:200_000]:
            return ("o arquivo está protegido (rótulo de confidencialidade ou senha do "
                    "Office). Abra no Excel, remova a proteção ou use 'Salvar como' .xlsx "
                    "sem rótulo, e envie de novo.")
        return ("o arquivo está no formato antigo .xls. Abra no Excel e use "
                "'Salvar como' > Pasta de Trabalho do Excel (.xlsx).")
    texto = conteudo[:2000].decode("utf-8", errors="ignore").lstrip("﻿").lower()
    if texto.startswith(("<html", "<!doctype", "<table")) or "<html" in texto[:200]:
        return ("o arquivo é uma página HTML com extensão .xlsx (algumas exportações fazem "
                "isso). Abra no Excel e use 'Salvar como' .xlsx.")
    if ";" in texto or "," in texto:
        return ("o arquivo parece ser CSV/texto com extensão .xlsx. Abra no Excel e use "
                "'Salvar como' .xlsx.")
    return "o arquivo não está em um formato de planilha reconhecido."


def ler_exportacao(arquivo: str | bytes | BinaryIO) -> list[dict[str, Any]]:
    if isinstance(arquivo, (bytes, bytearray)):
        problema = diagnosticar_arquivo(bytes(arquivo))
        if problema:
            raise ValueError(f"Não foi possível ler a planilha: {problema}")
    origem = BytesIO(arquivo) if isinstance(arquivo, (bytes, bytearray)) else arquivo
    try:
        try:
            planilha = pd.ExcelFile(origem)
        except TypeError:
            # Estilo inválido gravado pelo sistema de origem (ex.: Manifesto do
            # FTQ Online): repara só o styles.xml e tenta de novo.
            reparado = reparar_estilos_xlsx(
                bytes(arquivo) if isinstance(arquivo, (bytes, bytearray)) else b"")
            if reparado is None:
                raise
            planilha = pd.ExcelFile(BytesIO(reparado))
    except Exception as erro:
        raise ValueError(
            f"Não foi possível ler o arquivo como planilha Excel ({type(erro).__name__}). "
            "Abra no Excel, use 'Salvar como' .xlsx e envie de novo."
        ) from erro
    for aba in planilha.sheet_names:
        dados = planilha.parse(aba, header=0)
        por_chave = {chave_coluna(c): c for c in dados.columns}
        if all(_COLUNAS[c] in por_chave for c in _OBRIGATORIAS):
            break
    else:
        raise ValueError(
            "Não encontrei uma aba com as colunas JIT, LINHA, LANÇAMENTO FTQ e DEFEITO."
        )
    linhas = []
    for _, bruto in dados.iterrows():
        valores = {
            campo: (bruto[por_chave[nome]] if nome in por_chave else None)
            for campo, nome in _COLUNAS.items()
        }
        if _vazio(_texto(valores["jit"])):
            continue
        linhas.append(valores)
    return linhas


# ---------------------------------------------------------------------------
# Resolução contra os cadastros (com aliases)
# ---------------------------------------------------------------------------


@dataclass
class Contexto:
    aliases: dict[tuple[str, str], int]
    produtos: dict[str, Any]
    produto_linha: dict[int, int | None]
    linha_codigo: dict[int, str]
    postos: dict[tuple[int, str], int]
    pns: dict[str, int]
    defeitos: dict[str, int]
    turnos: list[Any]
    turno_por_numero: dict[str, int]
    pessoas: list[tuple[int, str]]


def carregar_contexto(conexao: Any) -> Contexto:
    produtos = conexao.execute(
        select(_PRODUTOS.c.id, _PRODUTOS.c.descricao, _PRODUTOS.c.linha_id)
    ).all()
    pns: dict[str, int] = {}
    for linha in conexao.execute(select(_PNS.c.id, _PNS.c.pn_cliente, _PNS.c.ativo)):
        for pn in str(linha.pn_cliente or "").split("/"):
            if pn.strip() and (linha.ativo or normalizar_codigo(pn) not in pns):
                pns[normalizar_codigo(pn)] = linha.id
    turnos = conexao.execute(
        select(_TURNOS.c.id, _TURNOS.c.codigo, _TURNOS.c.hora_inicio, _TURNOS.c.hora_fim)
        .where(_TURNOS.c.ativo.is_(True)).order_by(_TURNOS.c.hora_inicio)
    ).all()
    return Contexto(
        aliases={(l.tipo, l.texto_chave): l.alvo_id
                 for l in conexao.execute(select(aliases))},
        produtos={chave_nome(p.descricao): p.id for p in produtos},
        produto_linha={p.id: p.linha_id for p in produtos},
        linha_codigo={l.id: l.codigo for l in conexao.execute(select(_LINHAS.c.id, _LINHAS.c.codigo))},
        postos={},
        pns=pns,
        defeitos={chave_nome(d.descricao): d.id
                  for d in conexao.execute(select(_DEFEITOS.c.id, _DEFEITOS.c.descricao))},
        turnos=list(turnos),
        # TURNO "1"/"2" da exportação = turnos na ordem do horário de início.
        turno_por_numero={str(i + 1): t.id for i, t in enumerate(turnos)},
        pessoas=[(p.id, chave_nome(p.descricao)) for p in conexao.execute(
            select(_COLABORADORES.c.id, _COLABORADORES.c.descricao)
            .where(_COLABORADORES.c.ativo.is_(True)))],
    )


def casar_pessoa(nome: str, pessoas: list[tuple[int, str]]) -> int | None:
    """'MICHELLE PEREIRA' → colaborador cujo nome começa com MICHELLE e
    contém PEREIRA, se houver exatamente um."""
    partes = chave_nome(nome).split()
    if len(partes) < 2:
        return None
    candidatos = [
        pid for pid, completo in pessoas
        if completo.split()[:1] == partes[:1] and all(p in completo.split() for p in partes[1:])
    ]
    return candidatos[0] if len(candidatos) == 1 else None


def _via_alias(ctx: Contexto, tipo: str, chave: str,
               cadastro: dict[str, int]) -> tuple[int | None, bool]:
    """(id, ignorado): equivalência aprendida primeiro, depois o cadastro."""
    alias = ctx.aliases.get((tipo, chave))
    if alias == IGNORADO:
        return None, True
    return alias or cadastro.get(chave), False


def resolver(valores: dict[str, Any], ctx: Contexto) -> dict[str, Any]:
    """Converte uma linha da exportação no registro + lista de pendências."""
    pend = []
    linha_texto = _texto(valores["linha"])
    chave_linha = chave_nome(linha_texto)
    produto_id, produto_ignorado = _via_alias(ctx, "PRODUTO", chave_linha, ctx.produtos)
    if produto_id is None and not produto_ignorado:
        pend.append(PENDENCIA_PRODUTO)
    linha_id = ctx.produto_linha.get(produto_id) if produto_id else None
    posto_texto = _texto(valores["posto"]).upper()
    posto_id = None
    if _vazio(posto_texto):
        pend.append(PENDENCIA_POSTO)
    elif linha_id is None:
        if not produto_ignorado:
            pend.append(PENDENCIA_POSTO)  # resolve-se quando o produto for ligado
    else:
        posto_id = ctx.postos.get((linha_id, posto_texto))
    defeito_texto = _texto(valores["defeito"])
    defeito_id, defeito_ignorado = _via_alias(ctx, "DEFEITO", chave_nome(defeito_texto),
                                              ctx.defeitos)
    if defeito_id is None and not defeito_ignorado:
        pend.append(PENDENCIA_DEFEITO)
    pn_texto = _texto(valores["pn"])
    part_number_id = ctx.aliases.get(("PN", normalizar_codigo(pn_texto))) or \
        ctx.pns.get(normalizar_codigo(pn_texto))
    deteccao = _data_hora(valores["deteccao"])
    ocorrencia = _data_hora(valores["ocorrido"])
    turno_texto = _texto(valores["turno"])
    turno_id = ctx.turno_por_numero.get(turno_texto)
    inferido = False
    if turno_id is None:
        turno_id = turno_do_horario(ocorrencia or deteccao, ctx.turnos)
        inferido = turno_id is not None
    erro_texto = _texto(valores["errou"])
    erro_id = None
    if _vazio(erro_texto):
        pend.append(PENDENCIA_OPERADOR)
    else:
        alias = ctx.aliases.get(("OPERADOR", chave_nome(erro_texto)))
        erro_id = alias or (None if alias == IGNORADO else casar_pessoa(erro_texto, ctx.pessoas))
        if erro_id is None and alias != IGNORADO:
            pend.append(PENDENCIA_OPERADOR)
    registro_texto = _texto(valores["registrou"])
    tempo = None
    if ocorrencia and deteccao:
        minutos = int((deteccao - ocorrencia).total_seconds() // 60)
        if minutos < 0:
            pend.append(PENDENCIA_TEMPO)
        else:
            tempo = minutos
    cav1, cav2 = _texto(valores["cav1"]), _texto(valores["cav2"])
    n1, c1 = separar_cavidade(cav1)
    n2, c2 = separar_cavidade(cav2)
    return {
        "jit": _texto(valores["jit"]), "produto_id": produto_id, "linha_id": linha_id,
        "posto_id": posto_id, "part_number_id": part_number_id, "defeito_id": defeito_id,
        "turno_id": turno_id, "turno_inferido": inferido,
        "colaborador_erro_id": erro_id,
        "colaborador_registro_id": casar_pessoa(registro_texto, ctx.pessoas),
        "linha_texto": linha_texto, "posto_texto": "" if _vazio(posto_texto) else posto_texto,
        "pn_cliente_texto": pn_texto, "defeito_texto": defeito_texto,
        "turno_texto": turno_texto, "erro_texto": "" if _vazio(erro_texto) else erro_texto,
        "registro_texto": registro_texto, "local_deteccao": _texto(valores["local"]),
        "conector": _texto(valores["conector"]).upper(),
        "cavidade_1": "" if _vazio(cav1) else cav1, "cav1_numero": n1, "cav1_circuitos": c1,
        "cavidade_2": "" if _vazio(cav2) else cav2, "cav2_numero": n2, "cav2_circuitos": c2,
        "data_deteccao": deteccao, "data_ocorrencia": ocorrencia,
        "tempo_deteccao_minutos": tempo,
        "pendencias": ", ".join(pend),
        "status_saneamento": STATUS_PENDENTE if pend else STATUS_COMPLETO,
    }


def _garantir_postos(conexao, regs: list[dict[str, Any]], ctx: Contexto, usuario, motivo):
    """Cria no cadastro os postos (linha + posto) que ainda não existem."""
    for posto in conexao.execute(select(_POSTOS.c.id, _POSTOS.c.linha_id, _POSTOS.c.descricao)):
        ctx.postos[(posto.linha_id, posto.descricao.upper())] = posto.id
    for reg in regs:
        if reg["linha_id"] is None or not reg["posto_texto"]:
            continue
        chave = (reg["linha_id"], reg["posto_texto"])
        if chave not in ctx.postos:
            base = codigo_a_partir_do_nome(f"{ctx.linha_codigo[reg['linha_id']]} {reg['posto_texto']}")
            codigo = codigo_livre_conexao(conexao, "postos", base)
            ctx.postos[chave] = inserir_registro_conexao(
                conexao, "postos", codigo, reg["posto_texto"],
                {"linha_id": reg["linha_id"], "tipo": "MONTAGEM"}, usuario,
                motivo=motivo, tipo="IMPORTAÇÃO",
            )
        reg["posto_id"] = ctx.postos[chave]
        pend = [p for p in reg["pendencias"].split(", ") if p and p != PENDENCIA_POSTO]
        reg["pendencias"] = ", ".join(pend)
        reg["status_saneamento"] = STATUS_PENDENTE if pend else STATUS_COMPLETO


# ---------------------------------------------------------------------------
# Importação (recorrente, deduplicada)
# ---------------------------------------------------------------------------


@dataclass
class PlanoFTQ:
    arquivo: str
    novos: list[dict[str, Any]] = field(default_factory=list)
    duplicados: int = 0
    invalidos: int = 0

    def resumo(self) -> pd.DataFrame:
        pend = pd.Series([p for r in self.novos for p in r["pendencias"].split(", ") if p])
        linhas = [
            {"Item": "Registros novos", "Quantidade": len(self.novos)},
            {"Item": "Já importados (ignorados)", "Quantidade": self.duplicados},
            {"Item": "Sem data de lançamento (ignorados)", "Quantidade": self.invalidos},
            {"Item": "Novos completos",
             "Quantidade": sum(r["status_saneamento"] == STATUS_COMPLETO for r in self.novos)},
            {"Item": "Turno inferido pelo horário",
             "Quantidade": sum(bool(r["turno_inferido"]) for r in self.novos)},
        ]
        for nome, quantidade in pend.value_counts().items():
            linhas.append({"Item": f"Pendência: {nome}", "Quantidade": int(quantidade)})
        return pd.DataFrame(linhas)


def planejar_importacao(
    arquivo: str | bytes | BinaryIO, nome_arquivo: str, usuario: str,
    database_url: str | None = None,
) -> PlanoFTQ:
    linhas = ler_exportacao(arquivo)
    inicializar_esquema(database_url)
    plano = PlanoFTQ(arquivo=nome_arquivo)
    with obter_engine(database_url).connect() as conexao:
        exigir_permissao(conexao, usuario, PERMISSAO_IMPORTAR)
        ctx = carregar_contexto(conexao)
        for posto in conexao.execute(select(_POSTOS.c.id, _POSTOS.c.linha_id, _POSTOS.c.descricao)):
            ctx.postos[(posto.linha_id, posto.descricao.upper())] = posto.id
        existentes = set(conexao.execute(select(registros.c.hash)).scalars())
    vistos: set[str] = set()
    for valores in linhas:
        reg = resolver(valores, ctx)
        if reg["data_deteccao"] is None:
            plano.invalidos += 1
            continue
        reg["hash"] = hash_registro(valores["jit"], valores["conector"], valores["cav1"],
                                    valores["defeito"], reg["data_deteccao"])
        if reg["hash"] in existentes or reg["hash"] in vistos:
            plano.duplicados += 1
            continue
        vistos.add(reg["hash"])
        plano.novos.append(reg)
    return plano


def executar_importacao(plano: PlanoFTQ, usuario: str, database_url: str | None = None) -> dict:
    inicializar_esquema(database_url)
    motivo = f"Importação FTQ ({plano.arquivo})."
    with obter_engine(database_url).begin() as conexao:
        ator = exigir_permissao(conexao, usuario, PERMISSAO_IMPORTAR)
        ctx = carregar_contexto(conexao)
        existentes = set(conexao.execute(select(registros.c.hash)).scalars())
        novos = [dict(r) for r in plano.novos if r["hash"] not in existentes]
        postos_antes = len(conexao.execute(select(_POSTOS.c.id)).all())
        _garantir_postos(conexao, novos, ctx, ator["email"], motivo)
        agora = agora_utc()
        for reg in novos:
            reg.update(arquivo_origem=plano.arquivo, importado_em=agora,
                       importado_por=ator["email"])
        if novos:
            conexao.execute(insert(registros), novos)
        registrar_evento_conexao(
            conexao, ator["email"], "Importação FTQ",
            f"{len(novos)} registro(s) importados de {plano.arquivo}.",
            modulo=MODULO_QUALIDADE, entidade_tipo=ENTIDADE, entidade_id=plano.arquivo,
        )
        postos_criados = len(conexao.execute(select(_POSTOS.c.id)).all()) - postos_antes
    return {"registros": len(novos), "postos_criados": postos_criados}


def resumir_ftq(database_url: str | None = None) -> tuple[int, str, int]:
    """Resumo para a Central: (defeitos no último mês com dados, rótulo
    ``mm/aaaa`` desse mês, registros pendentes de saneamento). Só contagens,
    sem dado pessoal — como ``resumir_cns``."""
    inicializar_esquema(database_url)
    with obter_engine(database_url).connect() as conexao:
        ultima = conexao.execute(select(func.max(registros.c.data_deteccao))).scalar()
        pendentes = conexao.execute(
            select(func.count()).select_from(registros)
            .where(registros.c.status_saneamento == STATUS_PENDENTE)
        ).scalar() or 0
        if ultima is None:
            return 0, "", int(pendentes)
        if isinstance(ultima, str):
            ultima = datetime.fromisoformat(ultima)
        inicio = datetime(ultima.year, ultima.month, 1)
        fim = datetime(ultima.year + (ultima.month == 12), ultima.month % 12 + 1, 1)
        no_mes = conexao.execute(
            select(func.count()).select_from(registros).where(
                registros.c.data_deteccao >= inicio, registros.c.data_deteccao < fim
            )
        ).scalar() or 0
    return int(no_mes), f"{ultima.month:02d}/{ultima.year}", int(pendentes)


# ---------------------------------------------------------------------------
# Saneamento
# ---------------------------------------------------------------------------


def pendencias_agrupadas(usuario: str, database_url: str | None = None) -> pd.DataFrame:
    """Uma linha por (tipo, texto) pendente, com a quantidade de registros."""
    inicializar_esquema(database_url)
    with obter_engine(database_url).connect() as conexao:
        exigir_permissao(conexao, usuario, PERMISSAO_SANEAR)
        linhas = conexao.execute(
            select(registros.c.pendencias, registros.c.linha_texto, registros.c.defeito_texto,
                   registros.c.erro_texto, registros.c.posto_texto)
            .where(registros.c.status_saneamento == STATUS_PENDENTE)
        ).all()
    contagem: dict[tuple[str, str], int] = {}
    campos = {PENDENCIA_PRODUTO: "linha_texto", PENDENCIA_DEFEITO: "defeito_texto",
              PENDENCIA_OPERADOR: "erro_texto", PENDENCIA_POSTO: "posto_texto",
              PENDENCIA_TEMPO: None}
    for linha in linhas:
        for pendencia in filter(None, linha.pendencias.split(", ")):
            campo = campos.get(pendencia)
            texto = getattr(linha, campo) if campo else "(ocorrido depois do lançamento)"
            if pendencia == PENDENCIA_POSTO and texto:
                texto = f"{texto} (aguarda o produto)"
            chave = (pendencia, texto or "(vazio na exportação)")
            contagem[chave] = contagem.get(chave, 0) + 1
    return pd.DataFrame(
        [{"Pendência": p, "Texto": t, "Registros": n}
         for (p, t), n in sorted(contagem.items(), key=lambda i: (-i[1], i[0]))],
        columns=["Pendência", "Texto", "Registros"],
    )


def registrar_alias(
    tipo: str, texto: str, alvo_id: int, usuario: str, database_url: str | None = None
) -> int:
    """Grava a equivalência e reprocessa os registros pendentes. Retorna
    quantos registros mudaram."""
    if tipo not in TIPOS_ALIAS:
        raise ValueError("Tipo de equivalência inválido.")
    chave = normalizar_codigo(texto) if tipo == "PN" else chave_nome(texto)
    if not chave:
        raise ValueError("Texto vazio não pode ser mapeado.")
    inicializar_esquema(database_url)
    with obter_engine(database_url).begin() as conexao:
        ator = exigir_permissao(conexao, usuario, PERMISSAO_SANEAR)
        tabela = {"PRODUTO": _PRODUTOS, "DEFEITO": _DEFEITOS, "OPERADOR": _COLABORADORES,
                  "PN": _PNS}[tipo]
        alvo = conexao.execute(
            select(tabela.c.descricao).where(tabela.c.id == int(alvo_id))
        ).scalar_one_or_none()
        if alvo is None:
            raise ValueError("Registro de destino não encontrado.")
        existente = conexao.execute(
            select(aliases.c.id).where(aliases.c.tipo == tipo, aliases.c.texto_chave == chave)
        ).scalar_one_or_none()
        valores = dict(alvo_id=int(alvo_id), criado_em=agora_utc(), criado_por=ator["email"])
        if existente:
            conexao.execute(update(aliases).where(aliases.c.id == existente).values(**valores))
        else:
            conexao.execute(insert(aliases).values(tipo=tipo, texto_chave=chave, **valores))
        registrar_alteracoes_em_lote(conexao, [montar_alteracao(
            usuario=ator["email"], modulo=MODULO_QUALIDADE, entidade_tipo=ENTIDADE,
            entidade_id=f"Equivalência {tipo}", campo=texto, valor_antigo="",
            valor_novo=alvo, tipo_alteracao="EDIÇÃO", motivo="Saneamento FTQ",
        )])
        return _reprocessar_conexao(conexao, ator["email"])


def _reprocessar_conexao(conexao: Any, usuario: str) -> int:
    ctx = carregar_contexto(conexao)
    # Além dos pendentes, os que ficaram sem vínculo por "não identificável"
    # (completos, mas com id nulo) — para que ligar/desfazer depois os alcance.
    pendentes = conexao.execute(
        select(registros).where(or_(
            registros.c.status_saneamento == STATUS_PENDENTE,
            registros.c.produto_id.is_(None),
            registros.c.defeito_id.is_(None),
            registros.c.colaborador_erro_id.is_(None),
        ))
    ).mappings().all()
    novos = []
    for atual in pendentes:
        reg = resolver({
            "jit": atual["jit"], "linha": atual["linha_texto"], "posto": atual["posto_texto"],
            "pn": atual["pn_cliente_texto"], "deteccao": atual["data_deteccao"],
            "local": atual["local_deteccao"], "defeito": atual["defeito_texto"],
            "conector": atual["conector"], "cav1": atual["cavidade_1"],
            "cav2": atual["cavidade_2"], "registrou": atual["registro_texto"],
            "errou": atual["erro_texto"], "turno": atual["turno_texto"],
            "ocorrido": atual["data_ocorrencia"],
        }, ctx)
        reg["id"] = atual["id"]
        reg["_antes"] = atual
        novos.append(reg)
    _garantir_postos(conexao, novos, ctx, usuario, "Saneamento FTQ.")
    campos = ("produto_id", "linha_id", "posto_id", "part_number_id", "defeito_id",
              "turno_id", "colaborador_erro_id", "pendencias", "status_saneamento")
    mudaram = 0
    for reg in novos:
        mudancas = {c: reg[c] for c in campos if reg["_antes"][c] != reg[c]}
        if mudancas:
            conexao.execute(update(registros).where(registros.c.id == reg["id"]).values(**mudancas))
            mudaram += 1
    return mudaram


def _colaboradores(conexao: Any) -> list[dict[str, Any]]:
    return [dict(p) for p in conexao.execute(
        select(_COLABORADORES.c.id, _COLABORADORES.c.codigo, _COLABORADORES.c.descricao,
               _COLABORADORES.c.area, _COLABORADORES.c.turno, _COLABORADORES.c.ativo)
        .order_by(_COLABORADORES.c.ativo.desc(), _COLABORADORES.c.descricao)
    ).mappings()]


def candidatos_operador(
    texto: str, usuario: str, database_url: str | None = None
) -> list[dict[str, Any]]:
    """Colaboradores (ativos primeiro, depois desligados) cujo nome contém
    todas as partes do texto (ex.: 'JOSEANE SILVA' → todas as Joseanes com
    Silva no nome)."""
    partes = chave_nome(texto).split()
    if not partes:
        return []
    inicializar_esquema(database_url)
    with obter_engine(database_url).connect() as conexao:
        exigir_permissao(conexao, usuario, PERMISSAO_SANEAR)
        pessoas = _colaboradores(conexao)
    return [
        p for p in pessoas
        if all(parte in chave_nome(p["descricao"]).split() for parte in partes)
    ][:30]


def buscar_colaboradores(
    termo: str, usuario: str, database_url: str | None = None
) -> list[dict[str, Any]]:
    """Busca livre (ativos e desligados): matrícula contém o termo, ou cada
    palavra do termo é início de alguma palavra do nome ('ANA PIT' acha
    'ANA PITUBA ...'; 'ANA' sozinho acha todas as Anas)."""
    termos = chave_nome(termo).split()
    if not termos:
        return []
    codigo = normalizar_codigo(termo)
    inicializar_esquema(database_url)
    with obter_engine(database_url).connect() as conexao:
        exigir_permissao(conexao, usuario, PERMISSAO_SANEAR)
        pessoas = _colaboradores(conexao)

    def combina(pessoa: dict[str, Any]) -> bool:
        if codigo and codigo in normalizar_codigo(str(pessoa["codigo"] or "")):
            return True
        palavras = chave_nome(pessoa["descricao"]).split()
        return all(any(p.startswith(t) for p in palavras) for t in termos)

    return [p for p in pessoas if combina(p)][:50]


def ignorar_texto(
    tipo: str, texto: str, usuario: str, database_url: str | None = None
) -> int:
    """Marca o texto como "não identificável": para de gerar pendência (nesta
    e nas próximas importações). Os registros continuam nos indicadores."""
    if tipo not in TIPOS_IGNORAVEIS:
        raise ValueError("Esse tipo de pendência não pode ser ignorado.")
    chave = chave_nome(texto)
    if not chave:
        raise ValueError("Texto vazio não pode ser marcado.")
    inicializar_esquema(database_url)
    with obter_engine(database_url).begin() as conexao:
        ator = exigir_permissao(conexao, usuario, PERMISSAO_SANEAR)
        existente = conexao.execute(
            select(aliases.c.id).where(aliases.c.tipo == tipo, aliases.c.texto_chave == chave)
        ).scalar_one_or_none()
        valores = dict(alvo_id=IGNORADO, criado_em=agora_utc(), criado_por=ator["email"])
        if existente:
            conexao.execute(update(aliases).where(aliases.c.id == existente).values(**valores))
        else:
            conexao.execute(insert(aliases).values(tipo=tipo, texto_chave=chave, **valores))
        registrar_alteracoes_em_lote(conexao, [montar_alteracao(
            usuario=ator["email"], modulo=MODULO_QUALIDADE, entidade_tipo=ENTIDADE,
            entidade_id=f"Equivalência {tipo}", campo=texto, valor_antigo="",
            valor_novo="(não identificável)", tipo_alteracao="EDIÇÃO",
            motivo="Saneamento FTQ — marcado como não identificável",
        )])
        return _reprocessar_conexao(conexao, ator["email"])


def listar_ignorados(usuario: str, database_url: str | None = None) -> pd.DataFrame:
    inicializar_esquema(database_url)
    with obter_engine(database_url).connect() as conexao:
        exigir_permissao(conexao, usuario, PERMISSAO_SANEAR)
        linhas = conexao.execute(
            select(aliases.c.tipo, aliases.c.texto_chave, aliases.c.criado_em,
                   aliases.c.criado_por)
            .where(aliases.c.alvo_id == IGNORADO)
            .order_by(aliases.c.tipo, aliases.c.texto_chave)
        ).all()
    return pd.DataFrame(
        [{"Tipo": l.tipo, "Texto": l.texto_chave, "Marcado em": l.criado_em,
          "Por": l.criado_por} for l in linhas],
        columns=["Tipo", "Texto", "Marcado em", "Por"],
    )


def desfazer_ignorado(
    tipo: str, texto: str, usuario: str, database_url: str | None = None
) -> int:
    """Volta a cobrar o texto (remove a marcação) e reprocessa."""
    chave = chave_nome(texto)
    inicializar_esquema(database_url)
    with obter_engine(database_url).begin() as conexao:
        ator = exigir_permissao(conexao, usuario, PERMISSAO_SANEAR)
        apagados = conexao.execute(
            delete(aliases).where(aliases.c.tipo == tipo, aliases.c.texto_chave == chave,
                                  aliases.c.alvo_id == IGNORADO)
        ).rowcount
        if not apagados:
            raise ValueError("Essa marcação não existe mais.")
        registrar_alteracoes_em_lote(conexao, [montar_alteracao(
            usuario=ator["email"], modulo=MODULO_QUALIDADE, entidade_tipo=ENTIDADE,
            entidade_id=f"Equivalência {tipo}", campo=texto,
            valor_antigo="(não identificável)", valor_novo="", tipo_alteracao="EDIÇÃO",
            motivo="Saneamento FTQ — voltou a ser cobrado",
        )])
        return _reprocessar_conexao(conexao, ator["email"])


def criar_defeito(
    nome: str, categoria: str, criticidade: str, usuario: str,
    database_url: str | None = None,
) -> int:
    """Cria o defeito no cadastro (com o nome da exportação) e reprocessa."""
    from database.master_data import criar_registro

    criar_registro("defeitos", {
        "codigo": codigo_a_partir_do_nome(nome), "descricao": nome, "categoria": categoria,
        "criticidade": criticidade, "aplica_ftq": True,
    }, usuario, database_url)
    return reprocessar_pendentes(usuario, database_url)


def reprocessar_pendentes(usuario: str, database_url: str | None = None) -> int:
    inicializar_esquema(database_url)
    with obter_engine(database_url).begin() as conexao:
        ator = exigir_permissao(conexao, usuario, PERMISSAO_SANEAR)
        return _reprocessar_conexao(conexao, ator["email"])


# ---------------------------------------------------------------------------
# Leitura para o painel
# ---------------------------------------------------------------------------


def carregar_registros(
    usuario: str, database_url: str | None = None, *,
    inicio: datetime | None = None, fim: datetime | None = None,
) -> pd.DataFrame:
    """Registros com nomes dos cadastros. O nome de quem errou só vem para
    quem tem ``ftq.ver_operador`` (demais perfis veem só agregados)."""
    produto = _PRODUTOS.alias("produto")
    linha = _LINHAS.alias("linha")
    posto = _POSTOS.alias("posto")
    defeito = _DEFEITOS.alias("defeito")
    turno = _TURNOS.alias("turno")
    pessoa = _COLABORADORES.alias("pessoa")
    consulta = (
        select(
            registros.c.id, registros.c.jit, registros.c.data_deteccao,
            registros.c.data_ocorrencia, registros.c.tempo_deteccao_minutos,
            registros.c.local_deteccao, registros.c.conector,
            registros.c.cav1_numero, registros.c.cav1_circuitos,
            registros.c.cav2_numero, registros.c.cav2_circuitos,
            registros.c.status_saneamento, registros.c.turno_inferido,
            registros.c.linha_texto, registros.c.posto_texto, registros.c.defeito_texto,
            registros.c.pn_cliente_texto, registros.c.erro_texto,
            registros.c.colaborador_erro_id,
            produto.c.descricao.label("produto"), linha.c.codigo.label("linha"),
            posto.c.descricao.label("posto"), defeito.c.descricao.label("defeito"),
            turno.c.descricao.label("turno"), pessoa.c.descricao.label("operador"),
        )
        .select_from(
            registros.outerjoin(produto, registros.c.produto_id == produto.c.id)
            .outerjoin(linha, registros.c.linha_id == linha.c.id)
            .outerjoin(posto, registros.c.posto_id == posto.c.id)
            .outerjoin(defeito, registros.c.defeito_id == defeito.c.id)
            .outerjoin(turno, registros.c.turno_id == turno.c.id)
            .outerjoin(pessoa, registros.c.colaborador_erro_id == pessoa.c.id)
        )
        .order_by(registros.c.data_deteccao)
    )
    if inicio is not None:
        consulta = consulta.where(registros.c.data_deteccao >= inicio)
    if fim is not None:
        consulta = consulta.where(registros.c.data_deteccao < fim)
    inicializar_esquema(database_url)
    with obter_engine(database_url).connect() as conexao:
        ator = exigir_permissao(conexao, usuario, PERMISSAO_VER)
        dados = pd.DataFrame(conexao.execute(consulta).mappings().all())
    if dados.empty:
        return dados
    dados["produto"] = dados["produto"].fillna(dados["linha_texto"])
    dados["posto"] = dados["posto"].fillna(dados["posto_texto"].replace("", "(sem posto)"))
    dados["defeito"] = dados["defeito"].fillna(dados["defeito_texto"])
    dados["turno"] = dados["turno"].fillna("(não identificado)")
    dados["operador"] = dados["operador"].fillna(dados["erro_texto"].replace("", "(não identificado)"))
    from core.auth import tem_permissao

    if not tem_permissao(ator, PERMISSAO_OPERADOR):
        dados = dados.drop(columns=["operador", "erro_texto"])
    return dados


__all__ = [
    "PENDENCIA_DEFEITO",
    "PENDENCIA_OPERADOR",
    "PENDENCIA_POSTO",
    "PENDENCIA_PRODUTO",
    "PERMISSAO_IMPORTAR",
    "PERMISSAO_OPERADOR",
    "PERMISSAO_SANEAR",
    "PERMISSAO_VER",
    "PlanoFTQ",
    "IGNORADO",
    "TIPOS_IGNORAVEIS",
    "TURNOS_PADRAO",
    "aliases",
    "buscar_colaboradores",
    "candidatos_operador",
    "carregar_registros",
    "casar_pessoa",
    "desfazer_ignorado",
    "ignorar_texto",
    "listar_ignorados",
    "executar_importacao",
    "hash_registro",
    "pendencias_agrupadas",
    "resumir_ftq",
    "planejar_importacao",
    "registrar_alias",
    "registros",
    "reprocessar_pendentes",
    "separar_cavidade",
    "turno_do_horario",
]
