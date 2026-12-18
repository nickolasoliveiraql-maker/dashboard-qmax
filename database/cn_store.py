from __future__ import annotations

from datetime import date, datetime, timezone
import json
import re
from typing import Any

import pandas as pd
from sqlalchemy import (
    Column,
    DateTime,
    Index,
    Integer,
    String,
    Table,
    Text,
    and_,
    func,
    insert,
    inspect,
    or_,
    select,
    update,
)

from core.observability import medir_tempo
from core.business_rules import status_cn as calcular_status_cn
from core.business_rules import status_etapa as calcular_status_etapa
from core.business_rules import tem_valor as _tem_valor
from core.business_rules import (
    DIAS_ALERTA_PRAZO,
    DIAS_AVISO_PRAZO,
    SITUACAO_A_VENCER,
    SITUACAO_CRITICA,
    SITUACAO_NO_PRAZO,
    situacao_prazo_etapa,
)
from core.pagination import validar_paginacao
from core.time_utils import agora_utc as _agora
from core.time_utils import converter_para_horario_local
from sqlalchemy.exc import IntegrityError

from core.auth import exigir_permissao, usuarios, validar_motivo
from core.auth import validar_email as _validar_email
from database.audit_store import (
    ENTIDADE_CN,
    MODULO_CN,
    auditoria,
    consulta_auditoria,
    registrar_alteracao_conexao,
)
from database.cn_catalogo import (
    carregar_catalogo_conexao,
    resolver_cadastros_cn,
    sincronizar_catalogo_conexao,
)
from database.engine import (
    colunas_da_tabela,
    inicializar_esquema,
    metadata,
    migracao,
)
from database.engine import obter_engine as _engine


ETAPAS_CN = (
    "MYLAR/AJUDA VISUAL (ATBO)",
    "MYLAR/AJUDA VISUAL (QUALY)",
    "MASTER BOARD (ATBO)",
    "MASTER BOARD (QUALY)",
    "PROG. (ATBO)",
    "PROG. (QUALY)",
    "DUPLICAÇÃO",
    "MYLAR DE INSP.",
    "DATA BP",
    "PPAP",
)
STATUS_ETAPA = ("PENDENTE", "EM ANDAMENTO", "CONCLUÍDO", "ATRASADO")
STATUS_CN = ("PROGRAMADO", "IMPLEMENTADO", "ATRASADO")
CRITICIDADES = ("Alta", "Média", "Baixa")

cn_referencias = Table(
    "cn_referencias",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("familia", Text, nullable=False, default=""),
    Column("descricao", Text, nullable=False, default=""),
    Column("codigo_linha", Text, nullable=False, default=""),
)

cn_registros = Table(
    "cn_registros",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("numero_cn", String(200), nullable=False, unique=True),
    Column("familia", Text, nullable=False),
    Column("descricao", Text, nullable=False),
    Column("codigo_linha", Text, nullable=False, default=""),
    Column("codigo_cn", Text, nullable=False),
    Column("resumo_modificacao", Text, nullable=False, default=""),
    Column("observacao", Text, nullable=False, default=""),
    Column("status", String(30), nullable=False),
    Column("responsavel_email", String(320), nullable=False),
    Column("criticidade", String(20), nullable=False, default="Média"),
    Column("data_criacao", DateTime(timezone=True), nullable=False),
    Column("data_atualizacao", DateTime(timezone=True), nullable=False),
    Column("usuario_criacao", String(320), nullable=False),
    # Arquivamento (soft delete): CNs nunca são apagadas fisicamente.
    Column("excluido_em", DateTime(timezone=True)),
    Column("excluido_por", String(320)),
    Column("motivo_exclusao", Text),
    # Vínculo com os Cadastros Mestres (ciclo 0.4), derivado dos textos
    # familia/descricao/codigo_linha a cada gravação. Nulo = não casou
    # (aparece no saneamento).
    Column("programa_id", Integer),
    Column("produto_id", Integer),
    Column("linha_id", Integer),
)
Index("ix_cn_registros_status", cn_registros.c.status)
Index("ix_cn_registros_excluido_em", cn_registros.c.excluido_em)
INDICES_CADASTROS_CN = (
    Index("ix_cn_registros_produto_id", cn_registros.c.produto_id),
    Index("ix_cn_registros_linha_id", cn_registros.c.linha_id),
)

# Filtro padrão de todas as leituras operacionais.
CN_ATIVA = cn_registros.c.excluido_em.is_(None)

ENTIDADE_CADASTRO_MESTRE = "CADASTRO MESTRE"
ENTIDADE_RESPONSAVEL = "RESPONSÁVEL"
TIPO_ARQUIVAMENTO = "ARQUIVAMENTO"
TIPO_RESTAURACAO = "RESTAURAÇÃO"
CAMPO_IMPORTACAO = "Importação da planilha"
MOTIVO_IMPORTACAO_REFERENCIAS = "Atualização automática pela importação da planilha CN."
MOTIVO_RESPONSAVEL_AUTOMATICO = (
    "Inclusão automática de usuário ADMIN/QUALIDADE como responsável."
)
Index("ix_cn_registros_familia", cn_registros.c.familia)
Index(
    "ix_cn_registros_responsavel_criado",
    cn_registros.c.responsavel_email,
    cn_registros.c.data_criacao,
)

cn_etapas = Table(
    "cn_etapas",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("cn_id", Integer, nullable=False),
    Column("etapa", String(100), nullable=False),
    Column("data_planejada", String(30), nullable=False, default="NA"),
    Column("data_conclusao", String(30)),
    Column("responsavel_email", String(320), nullable=False),
    Column("data_recebimento", String(30)),
    Column("recebido_por", String(320)),
)
Index("ix_cn_etapas_cn_etapa", cn_etapas.c.cn_id, cn_etapas.c.etapa)
Index(
    "ix_cn_etapas_responsavel_prazo",
    cn_etapas.c.responsavel_email,
    cn_etapas.c.data_planejada,
)

cn_responsaveis = Table(
    "cn_responsaveis",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("usuario", String(320), nullable=False, unique=True),
    Column("email", String(320), nullable=False, unique=True),
    Column("setor", String(200), nullable=False),
    Column("ativo", Integer, nullable=False, default=1),
)

cn_confirmacoes = Table(
    "cn_confirmacoes",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("cn_id", Integer, nullable=False, unique=True),
    Column("status", String(30), nullable=False),
    Column("solicitada_em", DateTime(timezone=True), nullable=False),
    Column("data_hora", DateTime(timezone=True)),
    Column("usuario", String(320)),
)

cn_notificacoes = Table(
    "cn_notificacoes",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("cn_id", Integer, nullable=False),
    Column("destinatario", String(320), nullable=False),
    Column("tipo", String(100), nullable=False),
    Column("mensagem", Text, nullable=False),
    Column("data_hora", DateTime(timezone=True), nullable=False),
    Column("lida", Integer, nullable=False, default=0),
    # Regras de alerta v2 (migração cn_notificacoes_regras_v2). Nulos nas
    # notificações antigas.
    Column("etapa", String(100)),
    Column("severidade", String(20)),
    # Identifica o alerta (regra + etapa + prazo): impede duplicados mesmo
    # com várias sessões processando ao mesmo tempo.
    Column("chave", String(200)),
    Column("resolvida_em", DateTime(timezone=True)),
)
Index(
    "ix_cn_notificacoes_dest_data_id",
    cn_notificacoes.c.destinatario,
    cn_notificacoes.c.data_hora,
    cn_notificacoes.c.id,
)
Index("ix_cn_notificacoes_cn_id", cn_notificacoes.c.cn_id)
INDICE_CHAVE_NOTIFICACAO = Index(
    "ux_cn_notificacoes_chave",
    cn_notificacoes.c.cn_id,
    cn_notificacoes.c.destinatario,
    cn_notificacoes.c.chave,
    unique=True,
)

SEVERIDADES_NOTIFICACAO = ("INFO", "AVISO", "ALERTA", "CRÍTICO")

cn_backups = Table(
    "cn_backups",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("criado_em", DateTime(timezone=True), nullable=False),
    Column("criado_por", String(320), nullable=False),
    Column("quantidade_cns", Integer, nullable=False),
    Column("conteudo_json", Text, nullable=False),
)
Index("ix_cn_backups_criado_em", cn_backups.c.criado_em)

FAMILIA_REFERENCIA_GLOBAL = "Todas as famílias"

_VERSAO_REFERENCIAS_INICIAIS = "cn_referencias_mestres_2026_01"
_VERSAO_REFERENCIAS_COMPLEMENTARES = "cn_referencias_mestres_2026_02"
_REFERENCIAS_CNS_INICIAIS = (
    ("GM BSUV", "BODY BSUV", "GM GEM-20M"),
    ("GM BSUV", "CONSOLE BSUV", "GM GEM-80M"),
    ("GM BSUV", "FOG LAMP BSUV", "GM GEM-60M"),
    ("GM BSUV", "FRONT BUMPER BSUV", "GM GEM-90M"),
    ("GM BSUV", "FRONT DOOR CO DRIVER BSUV", "GM BSUV-PKP-70M"),
    ("GM BSUV", "FRONT DOOR DRIVER BSUV", "GM BSUV-PKP-74M"),
    ("GM BSUV", "IP EXTENSION BSUV", "GM GEM-42M"),
    ("GM BSUV", "LIFT GATE JPR BSUV", "GM GEM-43M"),
    ("GM BSUV", "LIFT GATE WRG BSUV", "GM GEM-41M"),
    ("GM BSUV", "REAR BUMPER BSUV", "GM GEM-91M"),
    ("GM BSUV", "REAR DOOR LEFT BSUV", "GM GEM-75M"),
    ("GM BSUV", "REAR DOOR RIGHT BSUV", "GM GEM-71M"),
    ("GM BSUV", "ROOF BSUV", "GM GEM-50M"),
    ("GM BSUV", "SUN ROOF BSUV", "GM GEM-50M"),
    ("GM PKP", "BODY PKP", "GM PKP-21M"),
    ("GM PKP", "BODY REAR JPR PKP", "GM PKP-110M"),
    ("GM PKP", "BODY REAR WRG PKP", "GM PKP-121M"),
    ("GM PKP", "CARGO LAMP PKP", "GM PKP-40M"),
    ("GM PKP", "CONSOLE PKP", "GM PKP-81M"),
    ("GM PKP", "END GATE PKP", "GM PKP-100M"),
    ("GM PKP", "FOG LAMP PKP", "GM PKP-60M"),
    ("GM PKP", "FRONT BUMPER PKP", "GM PKP-60/65M"),
    ("GM PKP", "FRONT DOOR CO DRIVER PKP", "GM BSUV-PKP-70M"),
    ("GM PKP", "FRONT DOOR DRIVER PKP", "GM BSUV-PKP-74M"),
    ("GM PKP", "IP EXTENSION PKP", "GM PKP-42M"),
    ("GM PKP", "REAR BUMPER PKP", "GM PKP-120M"),
    ("GM PKP", "REAR DOOR LEFT PKP", "GM PKP-73M"),
    ("GM PKP", "REAR DOOR RIGHT PKP", "GM PKP-72M"),
    ("GM PKP", "REAR VIEW CAMERA PKP", "GM PKP-40M"),
    ("GM PKP", "ROOF PKP", "GM PKP-51M"),
    ("GM BSUV/PKP", "CONSOLE BSUV/PKP", "GM BSUV/PKP-82M BC"),
    ("GM BSUV/PKP", "ENGINE LINHA 1 - MM1", "GM BSUV/PKP-34M"),
    ("GM BSUV/PKP", "ENGINE LINHA 2 - MM1", "GM BSUV/PKP-30/32M"),
    ("GM BSUV/PKP", "ENGINE LINHA 3 - MM3", "GM BSUV/PKP-31/33M"),
    ("GM BSUV/PKP", "IP BSUV/PKP", "GM GEM-12M BC"),
    ("VW", "AMAROK MIRGOR", "AMK-80M BC/AMK-81M BC"),
    ("VW", "YAPP", "VW YAPP-15M"),
    ("VW", "PRINCIPAL GP", "VW GP -13M"),
    ("VW", "PRINCIPAL KSK 246", "VW 246 - 20M BC"),
)
_REFERENCIAS_CNS_COMPLEMENTARES = (
    ("VW", "CABO MASSA", "NF-91M/E"),
    ("VW", "CABO BATERIA", "FX-92M/E"),
    ("GM BSUV/PKP", "ENGINE", "GM BSUV/PKP-36M BC"),
    ("GM PKP", "ENGINE MM3", "GM PKP-35M"),
    ("GM BSUV/PKP", "FRONT BUMPER PKP-BSUV", "GM BSUV-PKP-60E"),
    (
        FAMILIA_REFERENCIA_GLOBAL,
        "GERAL",
        "afeta todas as familias",
    ),
)


def _texto_referencia(valor: Any) -> str:
    return "" if valor is None or pd.isna(valor) else str(valor).strip()


def inicializar_banco(database_url: str | None = None) -> None:
    inicializar_esquema(database_url)


@migracao(
    ordem=20,
    versao="cn_etapas_recebimento_v1",
    descricao="Adiciona data_recebimento/recebido_por às etapas de CN",
)
def _migrar_colunas_recebimento_etapas(conexao: Any) -> None:
    colunas = colunas_da_tabela(conexao, "cn_etapas")
    if "data_recebimento" not in colunas:
        conexao.exec_driver_sql(
            "ALTER TABLE cn_etapas ADD COLUMN data_recebimento VARCHAR(30)"
        )
    if "recebido_por" not in colunas:
        conexao.exec_driver_sql(
            "ALTER TABLE cn_etapas ADD COLUMN recebido_por VARCHAR(320)"
        )


@migracao(
    ordem=21,
    versao="cn_confirmacoes_solicitada_em_v1",
    descricao="Adiciona solicitada_em às confirmações de CN",
)
def _migrar_coluna_solicitada_em(conexao: Any) -> None:
    if "solicitada_em" not in colunas_da_tabela(conexao, "cn_confirmacoes"):
        conexao.exec_driver_sql(
            "ALTER TABLE cn_confirmacoes ADD COLUMN solicitada_em DATETIME"
        )


@migracao(
    ordem=22,
    versao="cn_registros_arquivamento_v1",
    descricao="Adiciona excluido_em/excluido_por/motivo_exclusao às CNs",
)
def _migrar_colunas_arquivamento(conexao: Any) -> None:
    colunas = colunas_da_tabela(conexao, "cn_registros")
    for coluna, tipo in (
        ("excluido_em", "TIMESTAMP WITH TIME ZONE"
         if conexao.dialect.name == "postgresql" else "DATETIME"),
        ("excluido_por", "VARCHAR(320)"),
        ("motivo_exclusao", "TEXT"),
    ):
        if coluna not in colunas:
            conexao.exec_driver_sql(
                f"ALTER TABLE cn_registros ADD COLUMN {coluna} {tipo}"
            )
    indices = {
        indice["name"]
        for indice in inspect(conexao).get_indexes("cn_registros")
    }
    if "ix_cn_registros_excluido_em" not in indices:
        conexao.exec_driver_sql(
            "CREATE INDEX ix_cn_registros_excluido_em "
            "ON cn_registros (excluido_em)"
        )


@migracao(
    ordem=23,
    versao="cn_notificacoes_regras_v2",
    descricao="Notificações de CN com etapa, severidade, chave única e resolução",
)
def _migrar_notificacoes_regras_v2(conexao: Any) -> None:
    colunas = colunas_da_tabela(conexao, "cn_notificacoes")
    data_hora = (
        "TIMESTAMP WITH TIME ZONE" if conexao.dialect.name == "postgresql" else "DATETIME"
    )
    for coluna, tipo in (
        ("etapa", "VARCHAR(100)"),
        ("severidade", "VARCHAR(20)"),
        ("chave", "VARCHAR(200)"),
        ("resolvida_em", data_hora),
    ):
        if coluna not in colunas:
            conexao.exec_driver_sql(
                f"ALTER TABLE cn_notificacoes ADD COLUMN {coluna} {tipo}"
            )
    INDICE_CHAVE_NOTIFICACAO.create(conexao, checkfirst=True)


_FORMATOS_DATA_LEGADA = ("%d/%m/%Y", "%d-%m-%Y", "%Y-%m-%d %H:%M:%S", "%d/%m/%y")
_CAMPOS_DATA_ETAPA = ("data_planejada", "data_conclusao", "data_recebimento")


def _normalizar_data_legada(valor: Any, campo: str) -> Any:
    """ISO (AAAA-MM-DD) para datas gravadas em outro formato por versões
    antigas. Sem data reconhecível: "NA" no prazo e vazio nos demais."""
    if valor is None:
        return None
    texto = str(valor).strip()
    if not texto or texto.upper() == "NA":
        return valor
    try:
        return date.fromisoformat(texto).isoformat()
    except ValueError:
        pass
    for formato in _FORMATOS_DATA_LEGADA:
        try:
            return datetime.strptime(texto, formato).date().isoformat()
        except ValueError:
            continue
    return "NA" if campo == "data_planejada" else None


@migracao(
    ordem=24,
    versao="cn_etapas_datas_iso_v1",
    descricao="Normaliza para AAAA-MM-DD as datas de etapas gravadas em outro formato",
)
def _migrar_datas_etapas_iso(conexao: Any) -> None:
    linhas = conexao.execute(
        select(
            cn_etapas.c.id,
            cn_etapas.c.etapa,
            cn_registros.c.numero_cn,
            *(cn_etapas.c[campo] for campo in _CAMPOS_DATA_ETAPA),
        ).join(cn_registros, cn_registros.c.id == cn_etapas.c.cn_id)
    ).mappings().all()
    for linha in linhas:
        mudancas = {}
        for campo in _CAMPOS_DATA_ETAPA:
            novo = _normalizar_data_legada(linha[campo], campo)
            if novo != linha[campo]:
                mudancas[campo] = novo
        if not mudancas:
            continue
        conexao.execute(
            update(cn_etapas).where(cn_etapas.c.id == linha["id"]).values(**mudancas)
        )
        for campo, novo in mudancas.items():
            # O valor original fica preservado na auditoria.
            registrar_alteracao_conexao(
                conexao,
                usuario="sistema",
                modulo=MODULO_CN,
                entidade_tipo=ENTIDADE_CN,
                entidade_id=linha["numero_cn"],
                campo=f"{linha['etapa']} — {campo}",
                valor_antigo=linha[campo],
                valor_novo=novo,
                tipo_alteracao="SISTEMA",
                motivo="Normalização automática de data para o formato AAAA-MM-DD.",
            )


def _semear_referencias(
    conexao: Any,
    referencias: tuple[tuple[str, str, str], ...],
) -> None:
    existentes = {
        (linha["familia"], linha["descricao"]): linha["id"]
        for linha in conexao.execute(
            select(
                cn_referencias.c.id,
                cn_referencias.c.familia,
                cn_referencias.c.descricao,
            )
        ).mappings()
    }
    for familia, descricao, codigo_linha in referencias:
        referencia_id = existentes.get((familia, descricao))
        if referencia_id is None:
            resultado = conexao.execute(
                insert(cn_referencias).values(
                    familia=familia,
                    descricao=descricao,
                    codigo_linha=codigo_linha,
                )
            )
            existentes[(familia, descricao)] = int(
                resultado.inserted_primary_key[0]
            )
        else:
            conexao.execute(
                update(cn_referencias)
                .where(cn_referencias.c.id == referencia_id)
                .values(codigo_linha=codigo_linha)
            )


# As versões abaixo mantêm os nomes gravados pela antiga tabela cn_migracoes,
# que são importados para qmax_schema_migracoes e não são reaplicados.
@migracao(
    ordem=30,
    versao=_VERSAO_REFERENCIAS_INICIAIS,
    descricao="Cadastros mestres iniciais de CN",
)
def _semear_referencias_iniciais(conexao: Any) -> None:
    _semear_referencias(conexao, _REFERENCIAS_CNS_INICIAIS)


@migracao(
    ordem=31,
    versao=_VERSAO_REFERENCIAS_COMPLEMENTARES,
    descricao="Cadastros mestres complementares de CN",
)
def _semear_referencias_complementares(conexao: Any) -> None:
    _semear_referencias(conexao, _REFERENCIAS_CNS_COMPLEMENTARES)


def _normalizar_linhas_referencias(
    referencias: dict[str, Any],
) -> set[tuple[str, str, str]]:
    return {
        (
            _texto_referencia(linha.get("familia")),
            _texto_referencia(linha.get("descricao")),
            _texto_referencia(linha.get("codigo_linha")),
        )
        for linha in referencias.get("linhas", [])
        if any(
            _texto_referencia(linha.get(campo))
            for campo in ("familia", "descricao", "codigo_linha")
        )
    }


def _salvar_linhas_referencias_em_conexao(
    conexao: Any,
    linhas: set[tuple[str, str, str]],
    usuario: str,
    motivo: str,
) -> None:
    """A lista (família, descrição, linha) passa a viver nos Cadastros
    Mestres (programas, produtos, linhas): itens novos são criados, os que
    saíram da lista são desativados (nunca apagados), tudo auditado."""
    sincronizar_catalogo_conexao(
        conexao, sorted(linhas), usuario, motivo, desativar_ausentes=True
    )
    _vincular_cadastros(conexao)


def salvar_referencias_cns(
    referencias: dict[str, Any],
    usuario: str,
    database_url: str | None = None,
    *,
    motivo: str,
) -> None:
    linhas = _normalizar_linhas_referencias(referencias)
    motivo = validar_motivo(motivo)
    inicializar_banco(database_url)
    with _engine(database_url).begin() as conexao:
        actor = exigir_permissao(conexao, usuario, "cn.cadastros.editar")
        _salvar_linhas_referencias_em_conexao(
            conexao, linhas, actor["email"], motivo
        )


def _vincular_cadastros(conexao: Any, cn_ids: Any = None) -> int:
    """Preenche programa_id/produto_id/linha_id das CNs a partir dos textos.
    Retorna quantas CNs mudaram."""
    consulta = select(
        cn_registros.c.id,
        cn_registros.c.familia,
        cn_registros.c.descricao,
        cn_registros.c.codigo_linha,
        cn_registros.c.programa_id,
        cn_registros.c.produto_id,
        cn_registros.c.linha_id,
    )
    if cn_ids is not None:
        consulta = consulta.where(cn_registros.c.id.in_(list(cn_ids)))
    alteradas = 0
    for cn in conexao.execute(consulta).mappings().all():
        ids = resolver_cadastros_cn(
            conexao, cn["familia"], cn["descricao"], cn["codigo_linha"]
        )
        if any(cn[campo] != valor for campo, valor in ids.items()):
            conexao.execute(
                update(cn_registros).where(cn_registros.c.id == cn["id"]).values(**ids)
            )
            alteradas += 1
    return alteradas


@migracao(
    ordem=52,
    versao="cn_catalogo_cadastros_mestres_v1",
    descricao="Copia as referências de CN para Programas/Produtos/Linhas",
)
def _migrar_catalogo_para_cadastros(conexao: Any) -> None:
    itens = [
        (linha.familia, linha.descricao, linha.codigo_linha)
        for linha in conexao.execute(
            select(
                cn_referencias.c.familia,
                cn_referencias.c.descricao,
                cn_referencias.c.codigo_linha,
            ).order_by(cn_referencias.c.id)
        )
    ]
    sincronizar_catalogo_conexao(
        conexao, itens, "sistema",
        "Migração das referências de CN para os Cadastros Mestres.",
        desativar_ausentes=False, tipo="IMPORTAÇÃO",
    )


@migracao(
    ordem=53,
    versao="cn_registros_cadastros_v1",
    descricao="Vincula as CNs a programa, produto e linha dos Cadastros Mestres",
)
def _migrar_vinculo_cadastros_cn(conexao: Any) -> None:
    colunas = colunas_da_tabela(conexao, "cn_registros")
    for coluna in ("programa_id", "produto_id", "linha_id"):
        if coluna not in colunas:
            conexao.exec_driver_sql(f"ALTER TABLE cn_registros ADD COLUMN {coluna} INTEGER")
    for indice in INDICES_CADASTROS_CN:
        indice.create(conexao, checkfirst=True)
    _vincular_cadastros(conexao)


def listar_cns_sem_cadastro(
    usuario: str,
    database_url: str | None = None,
) -> pd.DataFrame:
    """CNs ativas cujo programa/produto/linha não casou com os Cadastros
    Mestres (saneamento do ciclo 0.4)."""
    inicializar_banco(database_url)
    with _engine(database_url).connect() as conexao:
        exigir_permissao(conexao, usuario, "cn.editar")
        linhas = conexao.execute(
            select(
                cn_registros.c.numero_cn,
                cn_registros.c.familia,
                cn_registros.c.descricao,
                cn_registros.c.codigo_linha,
                cn_registros.c.programa_id,
                cn_registros.c.produto_id,
                cn_registros.c.linha_id,
            )
            .where(
                CN_ATIVA,
                or_(
                    cn_registros.c.programa_id.is_(None),
                    cn_registros.c.produto_id.is_(None),
                ),
            )
            .order_by(cn_registros.c.numero_cn)
        ).mappings().all()
    registros = []
    for linha in linhas:
        faltando = [
            nome
            for nome, campo in (("programa", "programa_id"), ("produto", "produto_id"))
            if linha[campo] is None
        ]
        registros.append({
            "CN": linha["numero_cn"],
            "Família (texto)": linha["familia"],
            "Descrição (texto)": linha["descricao"],
            "Linha (texto)": linha["codigo_linha"],
            "Não encontrado no cadastro": ", ".join(faltando),
        })
    return pd.DataFrame(
        registros,
        columns=["CN", "Família (texto)", "Descrição (texto)", "Linha (texto)",
                 "Não encontrado no cadastro"],
    )


def carregar_referencias_cns(
    database_url: str | None = None,
) -> dict[str, Any]:
    inicializar_banco(database_url)
    with _engine(database_url).connect() as conexao:
        linhas = carregar_catalogo_conexao(conexao)
    return {
        "familias": sorted({linha["familia"] for linha in linhas if linha["familia"]}),
        "descricoes": sorted(
            {linha["descricao"] for linha in linhas if linha["descricao"]}
        ),
        "codigo_linha": {
            linha["descricao"].casefold(): linha["codigo_linha"]
            for linha in linhas
            if linha["descricao"]
        },
        "linhas": linhas,
    }


def _auditar(
    conexao: Any,
    usuario: str,
    numero_cn: str,
    campo: str,
    antigo: Any,
    novo: Any,
    tipo: str = "EDIÇÃO",
    detalhe: str = "",
    motivo: str = "",
    entidade_tipo: str = ENTIDADE_CN,
) -> None:
    registrar_alteracao_conexao(
        conexao,
        usuario=usuario,
        modulo=MODULO_CN,
        entidade_tipo=entidade_tipo,
        entidade_id=numero_cn,
        campo=campo,
        valor_antigo=antigo,
        valor_novo=novo,
        tipo_alteracao=tipo,
        motivo=motivo,
        detalhe=detalhe,
    )


def _cn_ativa(conexao: Any, cn_id: int) -> Any:
    registro = conexao.execute(
        select(cn_registros).where(cn_registros.c.id == cn_id, CN_ATIVA)
    ).mappings().first()
    if registro is None:
        raise ValueError("A CN selecionada não existe ou está arquivada.")
    return registro


def _notificar(
    conexao: Any,
    cn_id: int,
    destinatario: str,
    tipo: str,
    mensagem: str,
    *,
    etapa: str | None = None,
    severidade: str = "INFO",
    chave: str | None = None,
) -> bool:
    """Grava uma notificação. Com ``chave``, a mesma notificação (CN +
    destinatário + chave) nunca é gravada duas vezes, mesmo com várias
    sessões processando alertas ao mesmo tempo. Retorna se gravou."""
    if severidade not in SEVERIDADES_NOTIFICACAO:
        raise ValueError(f"Severidade inválida: {severidade!r}.")
    valores = dict(
        cn_id=cn_id,
        destinatario=destinatario,
        tipo=tipo,
        mensagem=mensagem,
        data_hora=_agora(),
        lida=0,
        etapa=etapa,
        severidade=severidade,
        chave=chave,
    )
    if chave is None:
        conexao.execute(insert(cn_notificacoes).values(**valores))
        return True
    if conexao.dialect.name == "postgresql":
        from sqlalchemy.dialects.postgresql import insert as insert_dialeto
    else:
        from sqlalchemy.dialects.sqlite import insert as insert_dialeto
    resultado = conexao.execute(
        insert_dialeto(cn_notificacoes).values(**valores).on_conflict_do_nothing()
    )
    return resultado.rowcount == 1


def _resolver_notificacoes(
    conexao: Any, cn_id: int, etapa: str | None = None
) -> int:
    """Marca como resolvidos os alertas ainda abertos da CN (ou de uma etapa)."""
    filtros = [
        cn_notificacoes.c.cn_id == cn_id,
        cn_notificacoes.c.resolvida_em.is_(None),
        cn_notificacoes.c.chave.is_not(None),
    ]
    if etapa is not None:
        filtros.append(cn_notificacoes.c.etapa == etapa)
    return conexao.execute(
        update(cn_notificacoes).where(*filtros).values(resolvida_em=_agora())
    ).rowcount


def _criar_backup_cns_em_conexao(
    conexao: Any,
    usuario: str,
) -> tuple[int, str, int]:
    tabelas = {
        "cn_registros": cn_registros,
        "cn_etapas": cn_etapas,
        "cn_confirmacoes": cn_confirmacoes,
        "cn_notificacoes": cn_notificacoes,
    }
    conteudo = {
        nome: [
            dict(linha)
            for linha in conexao.execute(select(tabela)).mappings()
        ]
        for nome, tabela in tabelas.items()
    }
    conteudo_json = json.dumps(conteudo, ensure_ascii=False, default=str)
    quantidade_cns = len(conteudo["cn_registros"])
    resultado = conexao.execute(
        insert(cn_backups).values(
            criado_em=_agora(),
            criado_por=usuario,
            quantidade_cns=quantidade_cns,
            conteudo_json=conteudo_json,
        )
    )
    return int(resultado.inserted_primary_key[0]), conteudo_json, quantidade_cns


def criar_backup_cns(
    usuario: str,
    database_url: str | None = None,
) -> dict[str, Any]:
    inicializar_banco(database_url)
    with _engine(database_url).begin() as conexao:
        actor = exigir_permissao(conexao, usuario, "cn.backup")
        backup_id, conteudo_json, quantidade_cns = _criar_backup_cns_em_conexao(
            conexao,
            actor["email"],
        )
    return {
        "id": backup_id,
        "conteudo": conteudo_json.encode("utf-8"),
        "quantidade_cns": quantidade_cns,
    }


def listar_backups_cns(
    usuario: str,
    database_url: str | None = None,
) -> pd.DataFrame:
    inicializar_banco(database_url)
    with _engine(database_url).connect() as conexao:
        exigir_permissao(conexao, usuario, "cn.backup")
        return pd.read_sql(
            select(
                cn_backups.c.id,
                cn_backups.c.criado_em.label("Criado em"),
                cn_backups.c.criado_por.label("Criado por"),
                cn_backups.c.quantidade_cns.label("Quantidade de CNs"),
            ).order_by(cn_backups.c.id.desc()),
            conexao,
        )


def baixar_backup_cns(
    backup_id: int,
    usuario: str,
    database_url: str | None = None,
) -> bytes:
    inicializar_banco(database_url)
    with _engine(database_url).connect() as conexao:
        exigir_permissao(conexao, usuario, "cn.backup")
        conteudo = conexao.execute(
            select(cn_backups.c.conteudo_json).where(
                cn_backups.c.id == backup_id
            )
        ).scalar_one_or_none()
    if conteudo is None:
        raise ValueError("O backup de CN selecionado não existe.")
    return conteudo.encode("utf-8")


def _validar_codigo(codigo: Any, rotulo: str) -> str:
    texto = "" if codigo is None else str(codigo).strip()
    if not texto:
        raise ValueError(f"{rotulo} é obrigatório.")
    return texto


def _data_iso(valor: Any, campo: str, permitir_na: bool = False) -> str:
    if valor is None or (isinstance(valor, str) and not valor.strip()):
        return "NA" if permitir_na else ""
    if permitir_na and str(valor).strip().upper() == "NA":
        return "NA"
    if isinstance(valor, datetime):
        return valor.date().isoformat()
    if isinstance(valor, date):
        return valor.isoformat()
    texto = str(valor).strip()
    try:
        return date.fromisoformat(texto).isoformat()
    except ValueError as erro:
        raise ValueError(f"{campo}: use uma data válida ou NA.") from erro


def criar_cn(
    dados: dict[str, Any],
    etapas: dict[str, dict[str, Any]],
    usuario: str,
    database_url: str | None = None,
) -> int:
    inicializar_banco(database_url)
    numero = _validar_codigo(dados.get("numero_cn"), "Número CN")
    codigo = _validar_codigo(dados.get("codigo_cn"), "Código CN")
    responsavel = _validar_codigo(dados.get("responsavel_email"), "Responsável")
    familia = _validar_codigo(dados.get("familia"), "Família")
    descricao = _validar_codigo(dados.get("descricao"), "Descrição")
    criticidade = str(dados.get("criticidade", "Média"))
    if criticidade not in CRITICIDADES:
        raise ValueError("Criticidade inválida.")
    with _engine(database_url).begin() as conexao:
        actor = exigir_permissao(conexao, usuario, "cn.editar")
        responsavel_ativo = conexao.execute(
            select(cn_responsaveis.c.email).where(
                cn_responsaveis.c.email == responsavel.casefold(),
                cn_responsaveis.c.ativo == 1,
            )
        ).first()
        if responsavel_ativo is None:
            raise ValueError("Selecione um responsável ativo cadastrado.")
        try:
            resultado = conexao.execute(
                insert(cn_registros).values(
                    numero_cn=numero,
                    familia=familia,
                    descricao=descricao,
                    codigo_linha=str(dados.get("codigo_linha") or ""),
                    codigo_cn=codigo,
                    resumo_modificacao=str(dados.get("resumo_modificacao") or ""),
                    observacao=str(dados.get("observacao") or ""),
                    status="PROGRAMADO",
                    responsavel_email=responsavel,
                    criticidade=criticidade,
                    data_criacao=_agora(),
                    data_atualizacao=_agora(),
                    usuario_criacao=actor["email"],
                )
            )
        except IntegrityError as erro:
            arquivada = conexao.execute(
                select(cn_registros.c.id).where(
                    cn_registros.c.numero_cn == numero, ~CN_ATIVA
                )
            ).first()
            if arquivada is not None:
                raise ValueError(
                    "Já existe uma CN arquivada com esse número; restaure-a em "
                    "Administração CN's › CNs arquivadas."
                ) from erro
            raise ValueError("Já existe uma CN com esse número.") from erro
        cn_id = int(resultado.inserted_primary_key[0])
        for nome_etapa in ETAPAS_CN:
            valores = etapas.get(nome_etapa, {})
            responsavel_etapa = str(
                valores.get("responsavel_email") or responsavel
            ).casefold()
            if conexao.execute(
                select(cn_responsaveis.c.email).where(
                    cn_responsaveis.c.email == responsavel_etapa,
                    cn_responsaveis.c.ativo == 1,
                )
            ).first() is None:
                raise ValueError(f"Responsável inválido para a etapa {nome_etapa}.")
            conexao.execute(
                insert(cn_etapas).values(
                    cn_id=cn_id,
                    etapa=nome_etapa,
                    data_planejada=_data_iso(
                        valores.get("data_planejada", "NA"),
                        f"Prazo de {nome_etapa}",
                        permitir_na=True,
                    ),
                    data_conclusao=_data_iso(
                        valores.get("data_conclusao"),
                        f"Conclusão de {nome_etapa}",
                    )
                    or None,
                    responsavel_email=responsavel_etapa,
                )
            )
        conexao.execute(
            insert(cn_confirmacoes).values(
                cn_id=cn_id,
                status="PENDENTE",
                solicitada_em=_agora(),
            )
        )
        _auditar(conexao, actor["email"], numero, "Cadastro", "", codigo, "CRIAÇÃO")
        _notificar(
            conexao,
            cn_id,
            responsavel,
            "CN Criada",
            (
                f"A CN {numero} foi atribuída a você. Confirme o recebimento "
                "das etapas sob sua responsabilidade."
            ),
        )
        _vincular_cadastros(conexao, [cn_id])
    return cn_id


_CAMPOS_PLANILHA = (
    "familia",
    "descricao",
    "codigo_linha",
    "codigo_cn",
    "resumo_modificacao",
    "observacao",
)


def _valores_planilha(registro: dict[str, Any]) -> dict[str, str]:
    return {
        "familia": _validar_codigo(registro.get("familia"), "Família"),
        "descricao": _validar_codigo(registro.get("descricao"), "Descrição"),
        "codigo_linha": str(registro.get("codigo_linha") or ""),
        "codigo_cn": _validar_codigo(registro.get("codigo_cn"), "Código CN"),
        "resumo_modificacao": str(registro.get("resumo_modificacao") or ""),
        "observacao": str(registro.get("observacao") or ""),
    }


def _atualizar_cn_pela_planilha(
    conexao: Any,
    actor: Any,
    existente: Any,
    registro: dict[str, Any],
    restaurar: bool,
) -> None:
    """Atualiza dados e prazos de uma CN existente a partir da planilha.

    Conclusões, recebimentos e responsáveis já registrados são mantidos.
    """
    numero = existente["numero_cn"]
    cn_id = int(existente["id"])
    detalhe = (
        "Restaurada pela importação da planilha."
        if restaurar
        else "Atualizada pela reimportação da base."
    )
    if restaurar:
        _auditar(
            conexao, actor["email"], numero, CAMPO_IMPORTACAO,
            "ARQUIVADA", "ATIVA", TIPO_RESTAURACAO, detalhe,
            motivo="Reimportação de CN arquivada.",
        )
    valores = _valores_planilha(registro)
    for campo, novo in valores.items():
        if str(existente[campo] or "") != novo:
            _auditar(
                conexao, actor["email"], numero, campo,
                existente[campo], novo, "IMPORTAÇÃO", detalhe,
            )
    conexao.execute(
        update(cn_registros)
        .where(cn_registros.c.id == cn_id)
        .values(
            **valores,
            data_atualizacao=_agora(),
            excluido_em=None,
            excluido_por=None,
            motivo_exclusao=None,
        )
    )
    etapas_atuais = {
        linha["etapa"]: linha
        for linha in conexao.execute(
            select(cn_etapas).where(cn_etapas.c.cn_id == cn_id)
        ).mappings()
    }
    for nome_etapa in ETAPAS_CN:
        planejada = _data_iso(
            registro.get("etapas", {}).get(nome_etapa, "NA"),
            f"Prazo de {nome_etapa}",
            permitir_na=True,
        )
        atual = etapas_atuais.get(nome_etapa)
        if atual is None:
            conexao.execute(
                insert(cn_etapas).values(
                    cn_id=cn_id,
                    etapa=nome_etapa,
                    data_planejada=planejada,
                    data_conclusao=None,
                    responsavel_email=existente["responsavel_email"],
                )
            )
            continue
        if str(atual["data_planejada"] or "") != planejada:
            _auditar(
                conexao, actor["email"], numero,
                f"{nome_etapa} — data_planejada",
                atual["data_planejada"], planejada, "IMPORTAÇÃO", detalhe,
            )
            conexao.execute(
                update(cn_etapas)
                .where(cn_etapas.c.id == atual["id"])
                .values(data_planejada=planejada)
            )
    if restaurar:
        _notificar(
            conexao,
            cn_id,
            existente["responsavel_email"],
            "CN Restaurada",
            f"A CN {numero} foi restaurada pela importação da planilha.",
        )


def _importar_cns_em_conexao(
    conexao: Any,
    registros: list[dict[str, Any]],
    actor: Any,
    *,
    atualizar_existentes: bool = False,
) -> dict[str, int]:
    """Importa CNs. Novas são criadas; arquivadas são restauradas e
    atualizadas; ativas são ignoradas (ou atualizadas, na reimportação)."""
    resultado = {"novas": 0, "atualizadas": 0, "restauradas": 0, "duplicadas": 0}
    vistos: set[str] = set()
    for registro in registros:
        numero = _validar_codigo(registro.get("numero_cn"), "Número CN")
        codigo = _validar_codigo(registro.get("codigo_cn"), "Código CN")
        if numero in vistos:
            resultado["duplicadas"] += 1
            continue
        vistos.add(numero)
        existente = conexao.execute(
            select(cn_registros).where(cn_registros.c.numero_cn == numero)
        ).mappings().first()
        if existente is not None:
            arquivada = existente["excluido_em"] is not None
            if arquivada or atualizar_existentes:
                _atualizar_cn_pela_planilha(
                    conexao, actor, existente, registro, restaurar=arquivada
                )
                resultado["restauradas" if arquivada else "atualizadas"] += 1
            else:
                resultado["duplicadas"] += 1
            continue
        responsavel = _validar_codigo(
            registro.get("responsavel_email"), "Responsável"
        )
        responsavel_ativo = conexao.execute(
            select(cn_responsaveis.c.email).where(
                cn_responsaveis.c.email == responsavel.casefold(),
                cn_responsaveis.c.ativo == 1,
            )
        ).first()
        if responsavel_ativo is None:
            raise ValueError("Selecione um responsável ativo cadastrado.")
        valores = {
            "numero_cn": numero,
            **_valores_planilha(registro),
            "status": "PROGRAMADO",
            "responsavel_email": responsavel,
            "criticidade": "Média",
            "data_criacao": _agora(),
            "data_atualizacao": _agora(),
            "usuario_criacao": actor["email"],
        }
        novo = conexao.execute(insert(cn_registros).values(**valores))
        cn_id = int(novo.inserted_primary_key[0])
        for nome_etapa in ETAPAS_CN:
            conexao.execute(
                insert(cn_etapas).values(
                    cn_id=cn_id,
                    etapa=nome_etapa,
                    data_planejada=_data_iso(
                        registro.get("etapas", {}).get(nome_etapa, "NA"),
                        f"Prazo de {nome_etapa}",
                        permitir_na=True,
                    ),
                    data_conclusao=None,
                    responsavel_email=responsavel,
                )
            )
        conexao.execute(
            insert(cn_confirmacoes).values(
                cn_id=cn_id,
                status="PENDENTE",
                solicitada_em=_agora(),
            )
        )
        _auditar(
            conexao,
            actor["email"],
            numero,
            CAMPO_IMPORTACAO,
            "",
            codigo,
            "CRIAÇÃO",
        )
        _notificar(
            conexao,
            cn_id,
            responsavel,
            "CN Criada",
            f"A CN {numero} foi importada e atribuída a você. Confirme o recebimento.",
        )
        resultado["novas"] += 1
    _vincular_cadastros(conexao)
    return resultado


def importar_cns(
    registros: list[dict[str, Any]],
    usuario: str,
    database_url: str | None = None,
) -> dict[str, int]:
    inicializar_banco(database_url)
    with _engine(database_url).begin() as conexao:
        actor = exigir_permissao(conexao, usuario, "cn.importar")
        return _importar_cns_em_conexao(conexao, registros, actor)


def _arquivar_registro_cn(
    conexao: Any,
    usuario: str,
    registro: Any,
    tipo_auditoria: str,
    motivo: str,
    detalhe: str = "",
) -> None:
    """Arquiva a CN (soft delete). Etapas, confirmações e notificações são
    mantidas e voltam a valer se a CN for restaurada."""
    conexao.execute(
        update(cn_registros)
        .where(cn_registros.c.id == registro["id"])
        .values(
            excluido_em=_agora(),
            excluido_por=usuario,
            motivo_exclusao=motivo,
        )
    )
    _auditar(
        conexao,
        usuario,
        registro["numero_cn"],
        "Situação",
        "ATIVA",
        "ARQUIVADA",
        tipo_auditoria,
        detalhe,
        motivo=motivo,
    )


def arquivar_todas_cns(
    usuario: str,
    motivo: str,
    database_url: str | None = None,
) -> dict[str, int]:
    """Substitui o antigo "Limpar dados CN": gera backup e arquiva todas as
    CNs ativas, sem exclusão física."""
    motivo = validar_motivo(motivo)
    inicializar_banco(database_url)
    with _engine(database_url).begin() as conexao:
        actor = exigir_permissao(conexao, usuario, "cn.administrar")
        backup_id, _, quantidade_cns = _criar_backup_cns_em_conexao(
            conexao,
            actor["email"],
        )
        registros = conexao.execute(
            select(cn_registros).where(CN_ATIVA).order_by(cn_registros.c.id)
        ).mappings().all()
        for registro in registros:
            _arquivar_registro_cn(
                conexao,
                actor["email"],
                registro,
                TIPO_ARQUIVAMENTO,
                motivo,
                f"Arquivamento geral da base CN (backup #{backup_id}).",
            )
    return {
        "backup_id": backup_id,
        "cns_arquivadas": len(registros),
        "cns_no_backup": quantidade_cns,
    }


def reimportar_base_cns(
    registros: list[dict[str, Any]],
    usuario: str,
    database_url: str | None = None,
    referencias: dict[str, Any] | None = None,
) -> dict[str, int]:
    """Sincroniza a base com a planilha, numa transação: CNs da planilha são
    criadas, atualizadas ou restauradas; CNs ativas ausentes são arquivadas."""
    inicializar_banco(database_url)
    with _engine(database_url).begin() as conexao:
        actor = exigir_permissao(conexao, usuario, "cn.administrar")
        backup_id, _, quantidade_cns = _criar_backup_cns_em_conexao(
            conexao,
            actor["email"],
        )
        if referencias is not None:
            _salvar_linhas_referencias_em_conexao(
                conexao,
                _normalizar_linhas_referencias(referencias),
                actor["email"],
                MOTIVO_IMPORTACAO_REFERENCIAS,
            )
        importacao = _importar_cns_em_conexao(
            conexao, registros, actor, atualizar_existentes=True
        )
        numeros_planilha = {
            str(registro.get("numero_cn") or "").strip() for registro in registros
        }
        ausentes = [
            registro
            for registro in conexao.execute(
                select(cn_registros).where(CN_ATIVA)
            ).mappings().all()
            if registro["numero_cn"] not in numeros_planilha
        ]
        for registro in ausentes:
            _arquivar_registro_cn(
                conexao,
                actor["email"],
                registro,
                TIPO_ARQUIVAMENTO,
                "CN ausente na reimportação da base.",
                f"Backup #{backup_id} gerado previamente.",
            )
    return {
        "backup_id": backup_id,
        "cns_no_backup": quantidade_cns,
        "arquivadas": len(ausentes),
        **importacao,
    }


def atualizar_cn(
    cn_id: int,
    dados: dict[str, Any],
    usuario: str,
    database_url: str | None = None,
    *,
    motivo: str,
) -> None:
    inicializar_banco(database_url)
    with _engine(database_url).begin() as conexao:
        actor = exigir_permissao(conexao, usuario, "cn.editar")
        atual = _cn_ativa(conexao, cn_id)
        colunas = (
            "familia",
            "descricao",
            "codigo_linha",
            "codigo_cn",
            "resumo_modificacao",
            "observacao",
            "responsavel_email",
            "criticidade",
        )
        valores = {coluna: dados[coluna] for coluna in colunas}
        if valores["criticidade"] not in CRITICIDADES:
            raise ValueError("Criticidade inválida.")
        if not valores["responsavel_email"]:
            raise ValueError("Cada CN deve ter um responsável.")
        if conexao.execute(
            select(cn_responsaveis.c.email).where(
                cn_responsaveis.c.email == valores["responsavel_email"].casefold(),
                cn_responsaveis.c.ativo == 1,
            )
        ).first() is None:
            raise ValueError("Selecione um responsável ativo cadastrado.")
        alterados = [
            (campo, atual[campo], novo)
            for campo, novo in valores.items()
            if str(atual[campo] or "") != str(novo or "")
        ]
        if not alterados:
            return
        motivo = validar_motivo(motivo)
        for campo, antigo, novo in alterados:
            tipo = "ALTERAÇÃO DE RESPONSÁVEL" if campo == "responsavel_email" else "EDIÇÃO"
            _auditar(
                conexao, actor["email"], atual["numero_cn"], campo, antigo, novo,
                tipo, motivo=motivo,
            )
        conexao.execute(
            update(cn_registros)
            .where(cn_registros.c.id == cn_id)
            .values(**valores, data_atualizacao=_agora())
        )
        _vincular_cadastros(conexao, [cn_id])
        if atual["responsavel_email"] != valores["responsavel_email"]:
            confirmacao = conexao.execute(
                select(cn_confirmacoes).where(cn_confirmacoes.c.cn_id == cn_id)
            ).mappings().first()
            if confirmacao is not None:
                conexao.execute(
                    update(cn_confirmacoes)
                    .where(cn_confirmacoes.c.cn_id == cn_id)
                    .values(
                        status="PENDENTE",
                        solicitada_em=_agora(),
                        data_hora=None,
                        usuario=None,
                    )
                )
            _notificar(
                conexao,
                cn_id,
                valores["responsavel_email"],
                "CN Criada",
                f"A CN {atual['numero_cn']} foi atribuída a você. Confirme o recebimento.",
            )


def arquivar_cn(
    cn_id: int,
    usuario: str,
    motivo: str,
    database_url: str | None = None,
) -> None:
    motivo = validar_motivo(motivo)
    inicializar_banco(database_url)
    with _engine(database_url).begin() as conexao:
        actor = exigir_permissao(conexao, usuario, "cn.administrar")
        registro = _cn_ativa(conexao, cn_id)
        _arquivar_registro_cn(
            conexao,
            actor["email"],
            registro,
            TIPO_ARQUIVAMENTO,
            motivo,
            "CN arquivada pela Administração CN's.",
        )


def restaurar_cn(
    cn_id: int,
    usuario: str,
    motivo: str,
    database_url: str | None = None,
) -> None:
    motivo = validar_motivo(motivo)
    inicializar_banco(database_url)
    with _engine(database_url).begin() as conexao:
        actor = exigir_permissao(conexao, usuario, "cn.administrar")
        registro = conexao.execute(
            select(cn_registros).where(cn_registros.c.id == cn_id, ~CN_ATIVA)
        ).mappings().first()
        if registro is None:
            raise ValueError("A CN selecionada não está arquivada.")
        conexao.execute(
            update(cn_registros)
            .where(cn_registros.c.id == cn_id)
            .values(
                excluido_em=None,
                excluido_por=None,
                motivo_exclusao=None,
                data_atualizacao=_agora(),
            )
        )
        _auditar(
            conexao,
            actor["email"],
            registro["numero_cn"],
            "Situação",
            "ARQUIVADA",
            "ATIVA",
            TIPO_RESTAURACAO,
            "CN restaurada pela Administração CN's.",
            motivo=motivo,
        )


def listar_cns_arquivadas(
    usuario: str,
    database_url: str | None = None,
) -> pd.DataFrame:
    inicializar_banco(database_url)
    with _engine(database_url).connect() as conexao:
        exigir_permissao(conexao, usuario, "cn.administrar")
        return pd.read_sql(
            select(
                cn_registros.c.id,
                cn_registros.c.numero_cn.label("CN"),
                cn_registros.c.descricao.label("Descrição"),
                cn_registros.c.familia.label("Família"),
                cn_registros.c.excluido_em.label("Arquivada em"),
                cn_registros.c.excluido_por.label("Arquivada por"),
                cn_registros.c.motivo_exclusao.label("Motivo"),
            )
            .where(~CN_ATIVA)
            .order_by(cn_registros.c.excluido_em.desc()),
            conexao,
        )


def arquivar_cns_importadas(
    usuario: str,
    motivo: str,
    database_url: str | None = None,
) -> int:
    motivo = validar_motivo(motivo)
    inicializar_banco(database_url)
    with _engine(database_url).begin() as conexao:
        actor = exigir_permissao(conexao, usuario, "cn.administrar")
        registros = conexao.execute(
            select(cn_registros).where(
                CN_ATIVA,
                cn_registros.c.numero_cn.in_(_consulta_numeros_cns_importadas()),
            )
        ).mappings().all()
        for registro in registros:
            _arquivar_registro_cn(
                conexao,
                actor["email"],
                registro,
                TIPO_ARQUIVAMENTO,
                motivo,
                "CN importada arquivada pela opção Arquivar importações.",
            )
    return len(registros)


def listar_numeros_cns_importadas(
    usuario: str,
    database_url: str | None = None,
) -> list[str]:
    """Números das CNs *ativas* cuja entrada mais recente veio da planilha."""
    inicializar_banco(database_url)
    with _engine(database_url).connect() as conexao:
        exigir_permissao(conexao, usuario, "cn.administrar")
        ativas = select(cn_registros.c.numero_cn).where(CN_ATIVA)
        return list(
            conexao.execute(
                _consulta_numeros_cns_importadas()
                .where(auditoria.c.entidade_id.in_(ativas))
                .order_by(auditoria.c.entidade_id)
            ).scalars()
        )


_TIPOS_ENTRADA_CN = ("CRIAÇÃO", TIPO_RESTAURACAO)


def _consulta_numeros_cns_importadas() -> Any:
    """CNs cuja entrada mais recente (criação ou restauração) veio da
    importação da planilha."""
    posterior = auditoria.alias("auditoria_posterior")
    return (
        select(auditoria.c.entidade_id)
        .where(
            auditoria.c.modulo == MODULO_CN,
            auditoria.c.entidade_tipo == ENTIDADE_CN,
            auditoria.c.campo == CAMPO_IMPORTACAO,
            auditoria.c.tipo_alteracao.in_(_TIPOS_ENTRADA_CN),
            ~select(posterior.c.id)
            .where(
                posterior.c.modulo == MODULO_CN,
                posterior.c.entidade_tipo == ENTIDADE_CN,
                posterior.c.entidade_id == auditoria.c.entidade_id,
                posterior.c.tipo_alteracao.in_(_TIPOS_ENTRADA_CN),
                posterior.c.id > auditoria.c.id,
            )
            .exists(),
        )
        .distinct()
    )


def atualizar_etapa(
    cn_id: int,
    nome_etapa: str,
    data_planejada: Any,
    data_conclusao: Any,
    responsavel_email: str,
    usuario: str,
    database_url: str | None = None,
    *,
    motivo: str = "",
) -> None:
    """Atualiza uma etapa. O motivo só é exigido quando um valor já
    preenchido é alterado (preencher pela primeira vez não exige)."""
    if nome_etapa not in ETAPAS_CN:
        raise ValueError("Etapa inválida.")
    planejada = _data_iso(data_planejada, "Data planejada", permitir_na=True)
    conclusao = _data_iso(data_conclusao, "Data real de conclusão") or None
    if not responsavel_email:
        raise ValueError("A etapa deve ter um responsável.")
    inicializar_banco(database_url)
    with _engine(database_url).begin() as conexao:
        actor = exigir_permissao(conexao, usuario, "cn.etapa.atualizar")
        if conexao.execute(
            select(cn_responsaveis.c.email).where(
                cn_responsaveis.c.email == responsavel_email.casefold(),
                cn_responsaveis.c.ativo == 1,
            )
        ).first() is None:
            raise ValueError("Selecione um responsável ativo cadastrado.")
        registro = _cn_ativa(conexao, cn_id)
        atual = conexao.execute(
            select(cn_etapas).where(
                cn_etapas.c.cn_id == cn_id, cn_etapas.c.etapa == nome_etapa
            )
        ).mappings().first()
        if atual is None:
            raise ValueError("A etapa não está cadastrada para esta CN.")
        if (
            actor["perfil"] == "LEITOR"
            and atual["responsavel_email"].casefold() != actor["email"].casefold()
        ):
            raise PermissionError(
                "Somente o responsável designado pode atualizar esta etapa."
            )
        if (
            actor["perfil"] == "LEITOR"
            and responsavel_email.casefold() != actor["email"].casefold()
        ):
            raise PermissionError("O responsável da etapa só pode ser alterado por ADMIN/QUALIDADE.")
        alterados = [
            (campo, atual[campo], novo)
            for campo, novo in (
                ("data_planejada", planejada),
                ("data_conclusao", conclusao),
                ("responsavel_email", responsavel_email),
            )
            if str(atual[campo] or "") != str(novo or "")
        ]
        if any(
            str(antigo or "").strip().upper() not in ("", "NA")
            for _, antigo, _ in alterados
        ):
            motivo = validar_motivo(motivo)
        else:
            motivo = str(motivo or "").strip()
        for campo, antigo, novo in alterados:
            _auditar(
                conexao,
                actor["email"],
                registro["numero_cn"],
                f"{nome_etapa} — {campo}",
                antigo,
                novo,
                "ALTERAÇÃO DE DATAS"
                if campo in ("data_planejada", "data_conclusao")
                else "ALTERAÇÃO DE RESPONSÁVEL",
                motivo=motivo,
            )
        conexao.execute(
            update(cn_etapas)
            .where(cn_etapas.c.id == atual["id"])
            .values(
                data_planejada=planejada,
                data_conclusao=conclusao,
                responsavel_email=responsavel_email,
            )
        )
        conexao.execute(
            update(cn_registros)
            .where(cn_registros.c.id == cn_id)
            .values(data_atualizacao=_agora())
        )


def confirmar_recebimento(
    cn_id: int,
    usuario: str,
    database_url: str | None = None,
) -> None:
    inicializar_banco(database_url)
    with _engine(database_url).begin() as conexao:
        actor = exigir_permissao(conexao, usuario, "cn.confirmar")
        cn = _cn_ativa(conexao, cn_id)
        if cn["responsavel_email"].casefold() != actor["email"].casefold():
            raise PermissionError("Somente o responsável designado pode confirmar.")
        confirmacao = conexao.execute(
            select(cn_confirmacoes).where(cn_confirmacoes.c.cn_id == cn_id)
        ).mappings().first()
        if confirmacao is None or confirmacao["status"] == "CONFIRMADO":
            return
        conexao.execute(
            update(cn_confirmacoes)
            .where(cn_confirmacoes.c.cn_id == cn_id)
            .values(status="CONFIRMADO", data_hora=_agora(), usuario=actor["email"])
        )
        _auditar(
            conexao,
            actor["email"],
            cn["numero_cn"],
            "Recebimento",
            "Pendente de Confirmação",
            "Confirmado",
            "CONFIRMAÇÃO DE RECEBIMENTO",
        )


def confirmar_recebimento_etapa(
    cn_id: int,
    nome_etapa: str,
    usuario: str,
    database_url: str | None = None,
) -> None:
    if nome_etapa not in ETAPAS_CN:
        raise ValueError("Etapa inválida.")
    inicializar_banco(database_url)
    agora = _agora()
    with _engine(database_url).begin() as conexao:
        actor = exigir_permissao(conexao, usuario, "cn.confirmar")
        cn = _cn_ativa(conexao, cn_id)
        etapa = conexao.execute(
            select(cn_etapas).where(
                cn_etapas.c.cn_id == cn_id,
                cn_etapas.c.etapa == nome_etapa,
            )
        ).mappings().first()
        if etapa is None:
            raise ValueError("A etapa não está cadastrada para esta CN.")
        if (
            actor["perfil"] == "LEITOR"
            and etapa["responsavel_email"].casefold() != actor["email"].casefold()
        ):
            raise PermissionError(
                "Somente o responsável designado pode confirmar esta etapa."
            )
        if _tem_valor(etapa["data_recebimento"]):
            return

        data_recebimento = agora.date().isoformat()
        conexao.execute(
            update(cn_etapas)
            .where(cn_etapas.c.id == etapa["id"])
            .values(
                data_recebimento=data_recebimento,
                recebido_por=actor["email"],
                data_conclusao=(
                    etapa["data_conclusao"]
                    if _tem_valor(etapa["data_conclusao"])
                    else data_recebimento
                ),
            )
        )
        _auditar(
            conexao,
            actor["email"],
            cn["numero_cn"],
            f"{nome_etapa} — Recebimento",
            "Pendente",
            f"Confirmado em {data_recebimento}",
            "CONFIRMAÇÃO DE RECEBIMENTO",
        )
        if not _tem_valor(etapa["data_conclusao"]):
            _auditar(
                conexao,
                actor["email"],
                cn["numero_cn"],
                f"{nome_etapa} — Data de conclusão",
                "",
                data_recebimento,
                "ALTERAÇÃO DE DATAS",
                "Conclusão registrada pela confirmação de recebimento da etapa.",
            )
        conexao.execute(
            update(cn_registros)
            .where(cn_registros.c.id == cn_id)
            .values(data_atualizacao=agora)
        )

        etapas = conexao.execute(
            select(cn_etapas.c.data_recebimento).where(cn_etapas.c.cn_id == cn_id)
        ).all()
        if len(etapas) == len(ETAPAS_CN) and all(
            _tem_valor(item.data_recebimento) for item in etapas
        ):
            confirmacao = conexao.execute(
                select(cn_confirmacoes).where(cn_confirmacoes.c.cn_id == cn_id)
            ).mappings().first()
            if confirmacao is None:
                conexao.execute(
                    insert(cn_confirmacoes).values(
                        cn_id=cn_id,
                        status="CONFIRMADO",
                        solicitada_em=agora,
                        data_hora=agora,
                        usuario=actor["email"],
                    )
                )
            elif confirmacao["status"] != "CONFIRMADO":
                conexao.execute(
                    update(cn_confirmacoes)
                    .where(cn_confirmacoes.c.cn_id == cn_id)
                    .values(
                        status="CONFIRMADO",
                        data_hora=agora,
                        usuario=actor["email"],
                    )
                )
                _auditar(
                    conexao,
                    actor["email"],
                    cn["numero_cn"],
                    "Recebimento de todas as etapas",
                    "Pendente",
                    "Confirmado",
                    "CONFIRMAÇÃO DE RECEBIMENTO",
                )


def _status_etapa(
    data_planejada: Any,
    data_conclusao: Any,
    hoje: date,
    data_recebimento: Any = None,
) -> str:
    return calcular_status_etapa(
        data_planejada, data_conclusao, hoje, data_recebimento
    )


def _status_cn(etapas: list[dict[str, Any]], hoje: date) -> str:
    return calcular_status_cn(etapas, hoje)


@medir_tempo("resumir_cns")
def resumir_cns(database_url: str | None = None) -> tuple[int, int]:
    inicializar_banco(database_url)
    engine = _engine(database_url)
    with engine.connect() as conexao:
        registros = pd.read_sql(
            select(cn_registros.c.id).where(CN_ATIVA), conexao
        )
        etapas = pd.read_sql(
            select(
                cn_etapas.c.cn_id,
                cn_etapas.c.data_planejada,
                cn_etapas.c.data_conclusao,
                cn_etapas.c.data_recebimento,
            ),
            conexao,
        )
    if registros.empty:
        return 0, 0

    etapas_por_cn: dict[int, list[dict[str, Any]]] = {}
    for etapa in etapas.to_dict("records"):
        etapas_por_cn.setdefault(int(etapa["cn_id"]), []).append(etapa)

    hoje = date.today()
    atrasadas = sum(
        _status_cn(etapas_por_cn.get(int(registro_id), []), hoje) == "ATRASADO"
        for registro_id in registros["id"]
    )
    return len(registros), int(atrasadas)


def _carregar_cns_com_status_persistido(
    database_url: str | None = None,
) -> tuple[pd.DataFrame, dict[int, str]]:
    engine = _engine(database_url)
    with engine.connect() as conexao:
        registros = pd.read_sql(
            select(
                cn_registros,
                cn_confirmacoes.c.status.label("status_confirmacao"),
                cn_confirmacoes.c.data_hora.label("confirmado_em"),
                cn_confirmacoes.c.usuario.label("confirmado_por"),
                cn_responsaveis.c.setor.label("setor_responsavel"),
            )
            .select_from(
                cn_registros.outerjoin(
                    cn_confirmacoes, cn_registros.c.id == cn_confirmacoes.c.cn_id
                ).outerjoin(
                    cn_responsaveis,
                    cn_registros.c.responsavel_email == cn_responsaveis.c.email,
                )
            )
            .where(CN_ATIVA)
            .order_by(cn_registros.c.data_criacao.desc()),
            conexao,
        )
        etapas = pd.read_sql(
            select(cn_etapas)
            .where(
                cn_etapas.c.cn_id.in_(select(cn_registros.c.id).where(CN_ATIVA))
            )
            .order_by(cn_etapas.c.cn_id, cn_etapas.c.id),
            conexao,
        )
    if registros.empty:
        return registros, {}
    status_persistidos = {
        int(registro["id"]): registro["status"]
        for registro in registros.to_dict("records")
    }
    mapa_etapas: dict[int, list[dict[str, Any]]] = {}
    if not etapas.empty:
        for item in etapas.to_dict("records"):
            mapa_etapas.setdefault(int(item["cn_id"]), []).append(item)
    hoje = date.today()
    for idx, registro in registros.iterrows():
        etapas_cn = mapa_etapas.get(int(registro["id"]), [])
        status_cn = _status_cn(etapas_cn, hoje)
        registros.at[idx, "status"] = status_cn
        for etapa in etapas_cn:
            etapa["status_calculado"] = _status_etapa(
                etapa.get("data_planejada"),
                etapa.get("data_conclusao"),
                hoje,
                etapa.get("data_recebimento"),
            )
        mapa_etapas[int(registro["id"])] = etapas_cn
    registros["etapas"] = registros["id"].map(mapa_etapas)
    return registros, status_persistidos


def versao_dados_cns(database_url: str | None = None) -> tuple:
    """Assinatura barata do estado das CNs para invalidar caches de tela.
    Toda gravação de CN/etapa/confirmação é auditada (append-only), então o
    maior id da auditoria muda a cada alteração — de qualquer usuário. As
    contagens cobrem gravações sem auditoria (ex.: migrações)."""
    inicializar_banco(database_url)
    with _engine(database_url).connect() as conexao:
        ultima_auditoria = conexao.execute(select(func.max(auditoria.c.id))).scalar()
        registros = conexao.execute(
            select(func.count(), func.max(cn_registros.c.data_atualizacao))
        ).one()
        etapas = conexao.execute(select(func.count()).select_from(cn_etapas)).scalar()
        confirmacoes = conexao.execute(
            select(func.count()).select_from(cn_confirmacoes)
        ).scalar()
    return (ultima_auditoria, registros[0], str(registros[1]), etapas, confirmacoes)


def carregar_cns(database_url: str | None = None) -> pd.DataFrame:
    inicializar_banco(database_url)
    registros, _ = _carregar_cns_com_status_persistido(database_url)
    return registros


def sincronizar_status_cns(database_url: str | None = None) -> int:
    inicializar_banco(database_url)
    registros, status_persistidos = _carregar_cns_com_status_persistido(database_url)
    alteracoes = [
        (
            int(registro["id"]),
            registro["numero_cn"],
            status_persistidos[int(registro["id"])],
            registro["status"],
        )
        for registro in registros.to_dict("records")
        if status_persistidos[int(registro["id"])] != registro["status"]
    ]
    if not alteracoes:
        return 0

    with _engine(database_url).begin() as conexao:
        for cn_id, numero, antigo, novo in alteracoes:
            _auditar(
                conexao,
                "sistema",
                numero,
                "Status",
                antigo,
                novo,
                "ALTERAÇÃO DE STATUS",
                "Status calculado automaticamente pelas etapas.",
            )
            conexao.execute(
                update(cn_registros)
                .where(cn_registros.c.id == cn_id)
                .values(status=novo)
            )
    return len(alteracoes)


def carregar_responsaveis(database_url: str | None = None) -> pd.DataFrame:
    inicializar_banco(database_url)
    with _engine(database_url).connect() as conexao:
        return pd.read_sql(
            select(cn_responsaveis)
            .where(cn_responsaveis.c.ativo == 1)
            .order_by(cn_responsaveis.c.usuario),
            conexao,
        )


def listar_responsaveis_administracao(
    usuario: str,
    database_url: str | None = None,
) -> pd.DataFrame:
    inicializar_banco(database_url)
    with _engine(database_url).connect() as conexao:
        exigir_permissao(conexao, usuario, "cn.responsaveis.administrar")
        return pd.read_sql(
            select(cn_responsaveis).order_by(cn_responsaveis.c.usuario),
            conexao,
        )


def administrar_responsavel(
    responsavel_id: int | None,
    nome: str,
    email: str,
    setor: str,
    ativo: bool,
    usuario: str,
    database_url: str | None = None,
    *,
    motivo: str,
) -> None:
    nome = str(nome or "").strip()
    email = _validar_email(str(email or ""))
    setor = str(setor or "").strip()
    if not nome or not setor:
        raise ValueError("Usuário, e-mail e setor são obrigatórios.")
    motivo = validar_motivo(motivo)

    inicializar_banco(database_url)
    with _engine(database_url).begin() as conexao:
        actor = exigir_permissao(conexao, usuario, "cn.responsaveis.administrar")
        if ativo and conexao.execute(
            select(usuarios.c.id).where(
                usuarios.c.email == email,
                usuarios.c.status == "ATIVO",
            )
        ).first() is None:
            raise ValueError("Somente um usuário ativo pode ser responsável ativo.")

        consulta = select(cn_responsaveis).where(
            cn_responsaveis.c.id == responsavel_id
        ) if responsavel_id is not None else select(cn_responsaveis).where(
            cn_responsaveis.c.email == email
        )
        atual = conexao.execute(consulta).mappings().first()
        duplicado = conexao.execute(
            select(cn_responsaveis.c.id).where(
                cn_responsaveis.c.email == email,
                cn_responsaveis.c.id != (atual["id"] if atual else -1),
            )
        ).first()
        if duplicado is not None:
            raise ValueError("Esse e-mail já está cadastrado como responsável.")

        valores = {
            "usuario": nome,
            "email": email,
            "setor": setor,
            "ativo": int(ativo),
        }
        if atual is None:
            conexao.execute(insert(cn_responsaveis).values(**valores))
            valores_antigos = {}
        else:
            valores_antigos = dict(atual)
            conexao.execute(
                update(cn_responsaveis)
                .where(cn_responsaveis.c.id == atual["id"])
                .values(**valores)
            )

        for campo, novo in valores.items():
            antigo = valores_antigos.get(campo, "")
            if str(antigo or "") != str(novo or ""):
                _auditar(
                    conexao,
                    actor["email"],
                    email,
                    campo,
                    antigo,
                    novo,
                    "GESTÃO DE RESPONSÁVEL",
                    motivo=motivo,
                    entidade_tipo=ENTIDADE_RESPONSAVEL,
                )


def salvar_responsavel(
    nome: str,
    email: str,
    setor: str,
    criado_por: str,
    database_url: str | None = None,
) -> None:
    if not nome.strip() or not email.strip() or not setor.strip():
        raise ValueError("Usuário, e-mail e setor são obrigatórios.")
    inicializar_banco(database_url)
    with _engine(database_url).begin() as conexao:
        actor = exigir_permissao(conexao, criado_por, "cn.responsaveis.editar")
        email_normalizado = email.strip().casefold()
        atual = conexao.execute(
            select(cn_responsaveis).where(cn_responsaveis.c.email == email_normalizado)
        ).mappings().first()
        novos = {"usuario": nome.strip(), "setor": setor.strip(), "ativo": 1}
        if atual is None:
            conexao.execute(
                insert(cn_responsaveis).values(email=email_normalizado, **novos)
            )
            antigos: dict[str, Any] = {}
        else:
            antigos = dict(atual)
            conexao.execute(
                update(cn_responsaveis)
                .where(cn_responsaveis.c.id == atual["id"])
                .values(**novos)
            )
        for campo, novo in novos.items():
            antigo = antigos.get(campo, "")
            if str(antigo or "") != str(novo or ""):
                _auditar(
                    conexao,
                    actor["email"],
                    email_normalizado,
                    campo,
                    antigo,
                    novo,
                    "GESTÃO DE RESPONSÁVEL",
                    motivo=MOTIVO_RESPONSAVEL_AUTOMATICO,
                    entidade_tipo=ENTIDADE_RESPONSAVEL,
                )


def carregar_auditoria(
    database_url: str | None = None,
    limite: int = 51,
    deslocamento: int = 0,
    *,
    usuario: str | None = None,
    busca_cn: str = "",
    busca_usuario: str = "",
    busca_campo: str = "",
    busca_tipo: str = "",
    data_inicio: date | None = None,
    data_fim: date | None = None,
) -> pd.DataFrame:
    if not usuario:
        raise PermissionError("É necessário autenticar para consultar a auditoria.")
    return _carregar_auditoria(
        usuario,
        "auditoria.ver",
        database_url,
        limite,
        deslocamento,
        busca_cn,
        busca_usuario,
        busca_campo,
        busca_tipo,
        data_inicio,
        data_fim,
    )


def carregar_auditoria_administracao(
    usuario: str,
    database_url: str | None = None,
    limite: int = 51,
    deslocamento: int = 0,
    *,
    busca_cn: str = "",
    busca_usuario: str = "",
    busca_campo: str = "",
    busca_tipo: str = "",
    data_inicio: date | None = None,
    data_fim: date | None = None,
) -> pd.DataFrame:
    return _carregar_auditoria(
        usuario,
        "auditoria.ver_global",
        database_url,
        limite,
        deslocamento,
        busca_cn,
        busca_usuario,
        busca_campo,
        busca_tipo,
        data_inicio,
        data_fim,
    )


def _carregar_auditoria(
    usuario: str,
    permissao: str,
    database_url: str | None,
    limite: int,
    deslocamento: int,
    busca_cn: str,
    busca_usuario: str,
    busca_campo: str,
    busca_tipo: str,
    data_inicio: date | None,
    data_fim: date | None,
) -> pd.DataFrame:
    validar_paginacao(limite, deslocamento)
    inicializar_banco(database_url)
    consulta = consulta_auditoria(
        modulo=MODULO_CN,
        busca_entidade=busca_cn,
        busca_usuario=busca_usuario,
        busca_campo=busca_campo,
        busca_tipo=busca_tipo,
        data_inicio=data_inicio,
        data_fim=data_fim,
    ).with_only_columns(
        auditoria.c.data_hora.label("Data/Hora"),
        auditoria.c.usuario.label("Usuário"),
        auditoria.c.entidade_id.label("CN"),
        auditoria.c.campo.label("Campo"),
        auditoria.c.valor_antigo.label("Valor Antigo"),
        auditoria.c.valor_novo.label("Valor Novo"),
        auditoria.c.tipo_alteracao.label("Tipo Alteração"),
        auditoria.c.motivo.label("Motivo"),
        auditoria.c.detalhe.label("Detalhe"),
    )
    with _engine(database_url).connect() as conexao:
        exigir_permissao(conexao, usuario, permissao)
        return pd.read_sql(
            consulta.limit(limite).offset(deslocamento),
            conexao,
        )


def carregar_notificacoes(
    destinatario: str,
    database_url: str | None = None,
    limite: int = 51,
    deslocamento: int = 0,
    *,
    usuario: str | None = None,
    lida: bool | None = None,
    busca: str = "",
    ativas: bool | None = None,
) -> pd.DataFrame:
    """``ativas``: True = só alertas não resolvidos; False = só resolvidos."""
    validar_paginacao(limite, deslocamento)
    if not usuario:
        raise PermissionError("É necessário autenticar para consultar notificações.")
    inicializar_banco(database_url)
    with _engine(database_url).connect() as conexao:
        actor = exigir_permissao(conexao, usuario, "cn.ver")
        if actor["email"] != destinatario.casefold():
            raise PermissionError("Só é permitido consultar as próprias notificações.")
        exigir_permissao(conexao, usuario, "cn.ver")
        filtros = [cn_notificacoes.c.destinatario == actor["email"], CN_ATIVA]
        if lida is not None:
            filtros.append(cn_notificacoes.c.lida == int(lida))
        # Alertas (com chave) ficam ativos até serem resolvidos; avisos
        # informativos (sem chave, ex.: "CN Criada") até serem lidos.
        informativa = cn_notificacoes.c.chave.is_(None)
        if ativas is True:
            filtros.append(
                and_(
                    cn_notificacoes.c.resolvida_em.is_(None),
                    or_(~informativa, cn_notificacoes.c.lida == 0),
                )
            )
        elif ativas is False:
            filtros.append(
                or_(
                    cn_notificacoes.c.resolvida_em.is_not(None),
                    and_(informativa, cn_notificacoes.c.lida == 1),
                )
            )
        busca = busca.strip()
        if busca:
            filtros.append(
                or_(
                    cn_notificacoes.c.tipo.contains(busca, autoescape=True),
                    cn_notificacoes.c.mensagem.contains(busca, autoescape=True),
                    cn_registros.c.numero_cn.contains(busca, autoescape=True),
                )
            )
        return pd.read_sql(
            select(
                cn_notificacoes.c.id,
                cn_notificacoes.c.tipo.label("Tipo"),
                cn_notificacoes.c.mensagem.label("Notificação"),
                cn_notificacoes.c.data_hora.label("Data/Hora"),
                cn_notificacoes.c.lida.label("Lida"),
                cn_registros.c.numero_cn.label("CN"),
                cn_notificacoes.c.severidade.label("Severidade"),
                cn_notificacoes.c.etapa.label("Etapa"),
                cn_notificacoes.c.resolvida_em.label("Resolvida em"),
            )
            .select_from(
                cn_notificacoes.join(
                    cn_registros, cn_notificacoes.c.cn_id == cn_registros.c.id
                )
            )
            .where(*filtros)
            .order_by(cn_notificacoes.c.data_hora.desc(), cn_notificacoes.c.id.desc())
            .limit(limite)
            .offset(deslocamento),
            conexao,
        )


def carregar_todas_notificacoes_administracao(
    usuario: str,
    database_url: str | None = None,
    limite: int = 51,
    deslocamento: int = 0,
) -> pd.DataFrame:
    validar_paginacao(limite, deslocamento)
    inicializar_banco(database_url)
    with _engine(database_url).connect() as conexao:
        exigir_permissao(conexao, usuario, "notificacoes.ver_todas")
        return pd.read_sql(
            select(
                cn_notificacoes.c.id,
                cn_notificacoes.c.destinatario.label("Destinatário"),
                cn_notificacoes.c.tipo.label("Tipo"),
                cn_notificacoes.c.severidade.label("Severidade"),
                cn_notificacoes.c.mensagem.label("Notificação"),
                cn_notificacoes.c.data_hora.label("Data/Hora"),
                cn_notificacoes.c.lida.label("Lida"),
                cn_notificacoes.c.resolvida_em.label("Resolvida em"),
                cn_registros.c.numero_cn.label("CN"),
            )
            .select_from(
                cn_notificacoes.join(
                    cn_registros, cn_notificacoes.c.cn_id == cn_registros.c.id
                )
            )
            .where(CN_ATIVA)
            .order_by(cn_notificacoes.c.data_hora.desc(), cn_notificacoes.c.id.desc())
            .limit(limite)
            .offset(deslocamento),
            conexao,
        )


def marcar_notificacao_lida(
    notificacao_id: int,
    usuario: str,
    database_url: str | None = None,
) -> None:
    inicializar_banco(database_url)
    with _engine(database_url).begin() as conexao:
        exigir_permissao(conexao, usuario, "cn.ver")
        conexao.execute(
            update(cn_notificacoes)
            .where(
                cn_notificacoes.c.id == notificacao_id,
                cn_notificacoes.c.destinatario == usuario.casefold(),
            )
            .values(lida=1)
        )


def _alertas_desejados(
    conexao: Any, agora: datetime, hoje: date
) -> dict[tuple[int, str, str], dict[str, Any]]:
    """Alertas que devem estar abertos agora, por (cn_id, destinatário, chave).

    A chave inclui o prazo: se o prazo mudar, o alerta antigo é encerrado e
    um novo pode ser emitido.
    """
    desejados: dict[tuple[int, str, str], dict[str, Any]] = {}

    def incluir(cn_id, destinatario, chave, **dados):
        if destinatario:
            desejados[(int(cn_id), str(destinatario).casefold(), chave)] = dados

    # Confirmação de recebimento da CN: 48 h (lembrete) e 72 h (alerta).
    pendentes = conexao.execute(
        select(
            cn_registros.c.id,
            cn_registros.c.numero_cn,
            cn_registros.c.responsavel_email,
            cn_confirmacoes.c.data_hora,
            cn_confirmacoes.c.solicitada_em,
            cn_registros.c.data_criacao,
        )
        .join(cn_confirmacoes, cn_registros.c.id == cn_confirmacoes.c.cn_id)
        .where(cn_confirmacoes.c.status == "PENDENTE", CN_ATIVA)
    ).mappings()
    for item in pendentes:
        inicio = item["solicitada_em"] or item["data_hora"] or item["data_criacao"]
        if inicio.tzinfo is None:
            inicio = inicio.replace(tzinfo=timezone.utc)
        horas = (agora - inicio).total_seconds() / 3600
        for limite, tipo, severidade in (
            (48, "CN sem confirmação — lembrete", "AVISO"),
            (72, "CN sem confirmação — alerta", "ALERTA"),
        ):
            if horas >= limite:
                incluir(
                    item["id"], item["responsavel_email"],
                    f"cn:{item['id']}:confirmacao_{limite}",
                    tipo=tipo, severidade=severidade, etapa=None,
                    mensagem=(
                        f"A CN {item['numero_cn']} aguarda confirmação de "
                        f"recebimento há mais de {limite} horas."
                    ),
                )

    # Prazos das etapas.
    gestores_qualidade = list(
        conexao.execute(
            select(usuarios.c.email).where(
                usuarios.c.perfil == "QUALIDADE", usuarios.c.status == "ATIVO"
            )
        ).scalars()
    )
    etapas = conexao.execute(
        select(
            cn_registros.c.id.label("cn_id"),
            cn_registros.c.numero_cn,
            cn_registros.c.responsavel_email.label("responsavel_cn"),
            cn_registros.c.criticidade,
            cn_etapas.c.id.label("etapa_id"),
            cn_etapas.c.etapa,
            cn_etapas.c.responsavel_email.label("responsavel_etapa"),
            cn_etapas.c.data_planejada,
            cn_etapas.c.data_conclusao,
            cn_etapas.c.data_recebimento,
        )
        .join(cn_etapas, cn_registros.c.id == cn_etapas.c.cn_id)
        .where(CN_ATIVA)
    ).mappings()
    for etapa in etapas:
        situacao, dias = situacao_prazo_etapa(
            etapa["data_planejada"], etapa["data_conclusao"],
            etapa["data_recebimento"], etapa["criticidade"], hoje,
        )
        if dias is None or situacao == SITUACAO_NO_PRAZO:
            continue
        prazo = date.fromisoformat(str(etapa["data_planejada"]).strip())
        prazo_texto = prazo.strftime("%d/%m/%Y")
        base = f"etapa:{etapa['etapa_id']}"
        descricao = f"a etapa {etapa['etapa']} da CN {etapa['numero_cn']}"
        comum = dict(etapa=etapa["etapa"])
        if situacao == SITUACAO_A_VENCER:
            if dias <= DIAS_ALERTA_PRAZO:
                quando = "vence hoje" if dias == 0 else f"vence em {dias} dia(s)"
                incluir(
                    etapa["cn_id"], etapa["responsavel_etapa"],
                    f"{base}:a_vencer_{DIAS_ALERTA_PRAZO}:{prazo}",
                    tipo="Prazo próximo", severidade="ALERTA",
                    mensagem=f"Atenção: {descricao} {quando} ({prazo_texto}).", **comum,
                )
            else:
                incluir(
                    etapa["cn_id"], etapa["responsavel_etapa"],
                    f"{base}:a_vencer_{DIAS_AVISO_PRAZO}:{prazo}",
                    tipo="Prazo próximo", severidade="AVISO",
                    mensagem=(
                        f"{descricao.capitalize()} vence em {dias} dia(s) ({prazo_texto})."
                    ),
                    **comum,
                )
            continue
        atraso = -dias
        incluir(
            etapa["cn_id"], etapa["responsavel_etapa"], f"{base}:vencida:{prazo}",
            tipo="Etapa vencida", severidade="ALERTA",
            mensagem=(
                f"{descricao.capitalize()} venceu em {prazo_texto} "
                f"({atraso} dia(s) de atraso)."
            ),
            **comum,
        )
        if situacao == SITUACAO_CRITICA:
            for destinatario in {etapa["responsavel_cn"], *gestores_qualidade}:
                incluir(
                    etapa["cn_id"], destinatario, f"{base}:critico:{prazo}",
                    tipo="Atraso crítico", severidade="CRÍTICO",
                    mensagem=(
                        f"Atraso crítico: {descricao} está {atraso} dia(s) atrasada "
                        f"(prazo {prazo_texto}, responsável "
                        f"{etapa['responsavel_etapa']}, criticidade {etapa['criticidade']})."
                    ),
                    **comum,
                )
    return desejados


def processar_escalonamentos(
    database_url: str | None = None,
    *,
    agora: datetime | None = None,
) -> int:
    """Emite os alertas de CN pendentes e encerra os que deixaram de valer
    (etapa concluída, prazo alterado, CN confirmada ou arquivada).

    Idempotente: pode rodar em várias sessões ao mesmo tempo sem duplicar.
    Retorna quantos alertas novos foram emitidos.
    """
    inicializar_banco(database_url)
    agora = agora or _agora()
    hoje = converter_para_horario_local(agora).date()
    criadas = 0
    with _engine(database_url).begin() as conexao:
        desejados = _alertas_desejados(conexao, agora, hoje)
        for (cn_id, destinatario, chave), dados in desejados.items():
            if _notificar(
                conexao, cn_id, destinatario, dados["tipo"], dados["mensagem"],
                etapa=dados["etapa"], severidade=dados["severidade"], chave=chave,
            ):
                criadas += 1
        abertas = conexao.execute(
            select(
                cn_notificacoes.c.id,
                cn_notificacoes.c.cn_id,
                cn_notificacoes.c.destinatario,
                cn_notificacoes.c.chave,
            ).where(
                cn_notificacoes.c.chave.is_not(None),
                cn_notificacoes.c.resolvida_em.is_(None),
            )
        ).all()
        encerrar = [
            linha.id
            for linha in abertas
            if (linha.cn_id, linha.destinatario.casefold(), linha.chave) not in desejados
        ]
        if encerrar:
            conexao.execute(
                update(cn_notificacoes)
                .where(cn_notificacoes.c.id.in_(encerrar))
                .values(resolvida_em=agora)
            )
    return criadas


def processar_notificacoes_cns(database_url: str | None = None) -> int:
    """Ponto de entrada usado pela tela (mantido por compatibilidade)."""
    return processar_escalonamentos(database_url)


def registrar_alerta_importacao(
    usuario: str,
    numero_cn: str,
    coluna: str,
    linha: int,
    detalhe: str,
    database_url: str | None = None,
) -> None:
    inicializar_banco(database_url)
    with _engine(database_url).begin() as conexao:
        exigir_permissao(conexao, usuario, "cn.importar")
        _auditar(
            conexao,
            usuario,
            numero_cn,
            coluna,
            "",
            detalhe,
            "ALERTA DE IMPORTAÇÃO",
            f"Linha {linha} — {detalhe}",
        )


def data_para_iso(valor: Any, coluna: str, linha: int) -> tuple[str, str | None]:
    if valor is None or (isinstance(valor, str) and valor.strip().upper() in {"", "-", "_", "?", "NULL", "NA"}):
        return "NA", None
    if isinstance(valor, datetime):
        return valor.date().isoformat(), None
    if isinstance(valor, date):
        return valor.isoformat(), None
    if isinstance(valor, (int, float)) and not isinstance(valor, bool):
        return "NA", f"Linha {linha}, coluna {coluna}: valor numérico não reconhecido como data."
    texto = str(valor).strip()
    candidatos = re.findall(r"\b\d{1,2}[/-]\d{1,2}[/-]\d{4}\b", texto)
    if len(candidatos) > 1:
        return "NA", f"Linha {linha}, coluna {coluna}: mais de uma data encontrada: {texto}"
    if len(candidatos) == 1:
        try:
            return datetime.strptime(candidatos[0].replace("-", "/"), "%d/%m/%Y").date().isoformat(), None
        except ValueError:
            return "NA", f"Linha {linha}, coluna {coluna}: data inválida: {candidatos[0]}"
    try:
        return datetime.strptime(texto, "%d/%m/%Y").date().isoformat(), None
    except ValueError:
        return "NA", f"Linha {linha}, coluna {coluna}: conteúdo não é uma data válida: {texto}"
