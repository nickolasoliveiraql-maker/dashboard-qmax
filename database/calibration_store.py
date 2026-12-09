from __future__ import annotations

from datetime import date, datetime
import hashlib
import json
import logging
import re
from typing import Any, Mapping

import pandas as pd
from sqlalchemy import (
    Column,
    DateTime,
    Index,
    Integer,
    LargeBinary,
    String,
    Table,
    Text,
    insert,
    select,
    update,
)
from sqlalchemy.exc import IntegrityError

from core.time_utils import APPLICATION_TIMEZONE, agora_utc
from core.pagination import validar_paginacao
from core.text_utils import normalizar_codigo

# Usuários/RBAC agora vivem em core.auth. Os nomes abaixo continuam
# reexportados por compatibilidade com imports existentes (removidos na etapa 6).
from core.auth import (  # noqa: F401
    PAPEIS_AUDITORIA,
    PERFIS_USUARIO,
    STATUS_USUARIO,
    administrador_configurado,
    alterar_perfil_usuario,
    aprovar_solicitacao,
    autenticar_usuario,
    criar_usuario,
    desativar_usuario,
    exigir_perfil,
    exigir_permissao,
    listar_usuarios,
    listar_usuarios_para_responsaveis,
    migrar_administrador_sqlite,
    normalizar_email,
    perfil_autorizado,
    provisionar_administrador,
    reativar_usuario,
    recuperar_primeiro_administrador,
    redefinir_senha_administrador,
    rejeitar_solicitacao,
    usuario_ativo,
    usuarios,
    validar_email,
)
from database.audit_store import (  # noqa: F401
    auditoria_alteracoes,
    auditoria_eventos,
    registrar_evento_conexao,
)
from database.engine import (  # noqa: F401
    DATABASE_PATH,
    DATABASE_URL_SECRET,
    LEGACY_DATABASE_PATH,
    REQUIRE_SHARED_DATABASE_SECRET,
    engine_para_url,
    inicializar_esquema,
    metadata,
    migrar_banco_local,
    obter_engine,
    url_configurada,
)


logger = logging.getLogger(__name__)

COLUNAS_EQUIPAMENTO = {
    "numero_equipamento": "Nº Equipamento",
    "descricao": "Descrição",
    "unidade": "Unidade",
    "capacidade": "Capacidade",
    "valor_divisao_resolucao": "Valor Divisão / Resolução",
    "faixa_uso": "Faixa de Uso",
    "local_uso": "Local de Uso",
    "proxima_calibracao": "Próxima Calibração",
    "status_calibracao": "Status Calibração",
    "data_calibracao": "Data Calibração",
    "setor": "Setor",
    "fabricante": "Fabricante",
    "status_equipamento": "Status Equipamento",
    "frequencia_calibracao": "FREQUENCIA_CALIBRACAO",
}

equipamentos = Table(
    "cal_equipamentos",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("codigo_normalizado", String(200), nullable=False, unique=True),
    *[
        Column(nome, Text)
        for nome in COLUNAS_EQUIPAMENTO
    ],
    Column("atualizado_em", DateTime(timezone=True), nullable=False),
)

certificados = Table(
    "cal_certificados",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("chave_analise", String(64), nullable=False, unique=True),
    Column("hash_pdf", String(64), nullable=False),
    Column("nome_arquivo", Text, nullable=False),
    Column("conteudo_pdf", LargeBinary, nullable=False),
    Column("resultado_json", Text, nullable=False),
    Column("medicoes_json", Text, nullable=False),
    Column("usuario", String(320), nullable=False),
    Column("criado_em", DateTime(timezone=True), nullable=False),
)
Index(
    "ix_cal_certificados_criado_id",
    certificados.c.criado_em,
    certificados.c.id,
)
Index(
    "ix_cal_equipamentos_proxima_calibracao",
    equipamentos.c.proxima_calibracao,
)
Index(
    "ix_cal_equipamentos_status_calibracao",
    equipamentos.c.status_calibracao,
)

# Aliases mantidos por compatibilidade com imports existentes; serão
# removidos na etapa final da unificação (imports passam a usar database.engine).
_url_configurada = url_configurada
_migrar_banco_local = migrar_banco_local
_engine_para_url = engine_para_url
_engine = obter_engine
_agora = agora_utc


def inicializar_banco(database_url: str | None = None) -> None:
    inicializar_esquema(database_url)


# Aliases de compatibilidade para nomes que migraram para core.auth /
# database.audit_store; removidos na etapa 6.
_normalizar_email = normalizar_email
_validar_email = validar_email
_registrar_evento = registrar_evento_conexao
_exigir_perfil = exigir_perfil


def registrar_evento(
    usuario: str,
    tipo_evento: str,
    descricao: str,
    equipamento: str = "",
    database_url: str | None = None,
) -> None:
    if not tipo_evento.strip() or not descricao.strip():
        raise ValueError("Tipo e descrição do evento são obrigatórios.")
    with _engine(database_url).begin() as conexao:
        actor = exigir_permissao(conexao, usuario, "eventos.registrar")
        _registrar_evento(
            conexao,
            actor["email"],
            tipo_evento.strip(),
            descricao.strip(),
            equipamento.strip(),
        )


def registrar_auditoria(
    usuario: str,
    equipamento: str,
    campo: str,
    valor_antigo: Any,
    valor_novo: Any,
    tipo_alteracao: str = "ALTERACAO",
    database_url: str | None = None,
) -> None:
    if not campo.strip() or not equipamento.strip():
        raise ValueError("Equipamento e campo são obrigatórios na auditoria.")
    codigo_normalizado = normalizar_codigo(equipamento)
    with _engine(database_url).begin() as conexao:
        actor = exigir_permissao(conexao, usuario, "eventos.registrar")
        conexao.execute(
            insert(auditoria_alteracoes).values(
                data_hora=_agora(),
                usuario=actor["email"],
                equipamento=equipamento.strip(),
                codigo_normalizado=codigo_normalizado,
                campo=campo.strip(),
                valor_antigo="" if valor_antigo is None else str(valor_antigo),
                valor_novo="" if valor_novo is None else str(valor_novo),
                tipo_alteracao=tipo_alteracao.strip().upper(),
            )
        )
        _registrar_evento(
            conexao,
            actor["email"],
            tipo_alteracao.strip().upper(),
            f"{campo.strip()} alterado de "
            f"'{'' if valor_antigo is None else valor_antigo}' para "
            f"'{'' if valor_novo is None else valor_novo}'.",
            equipamento.strip(),
        )


def importar_equipamentos(dataframe: pd.DataFrame, usuario: str) -> dict[str, int]:
    if dataframe.empty:
        raise ValueError("A planilha não contém equipamentos para importar.")
    linhas: list[dict[str, Any]] = []
    codigos: set[str] = set()
    for _, linha in dataframe.iterrows():
        registro = {
            coluna: linha.get(rotulo)
            for coluna, rotulo in COLUNAS_EQUIPAMENTO.items()
        }
        codigo = normalizar_codigo(registro["numero_equipamento"])
        if not codigo:
            raise ValueError("Há equipamento sem número; corrija a planilha antes de importar.")
        if codigo in codigos:
            raise ValueError(
                f"A planilha contém mais de uma linha para o equipamento "
                f"{registro['numero_equipamento']}."
            )
        codigos.add(codigo)
        registro["codigo_normalizado"] = codigo
        for coluna in COLUNAS_EQUIPAMENTO:
            valor = registro[coluna]
            if valor is None or pd.isna(valor):
                registro[coluna] = ""
            elif isinstance(valor, (pd.Timestamp, datetime, date)):
                registro[coluna] = valor.isoformat()
            else:
                registro[coluna] = str(valor).strip()
        linhas.append(registro)

    novos = 0
    atualizados = 0
    inalterados = 0
    with _engine().begin() as conexao:
        actor = exigir_permissao(conexao, usuario, "calibracao.importar")
        for registro in linhas:
            codigo = registro.pop("codigo_normalizado")
            existente = conexao.execute(
                select(equipamentos).where(
                    equipamentos.c.codigo_normalizado == codigo
                )
            ).mappings().first()
            if existente is None:
                valores = {
                    "codigo_normalizado": codigo,
                    **registro,
                    "atualizado_em": _agora(),
                }
                conexao.execute(insert(equipamentos).values(**valores))
                conexao.execute(
                    insert(auditoria_alteracoes).values(
                        data_hora=_agora(),
                        usuario=actor["email"],
                        equipamento=registro["numero_equipamento"],
                        codigo_normalizado=codigo,
                        campo="Cadastro",
                        valor_antigo="",
                        valor_novo="Equipamento cadastrado.",
                        tipo_alteracao="CADASTRO",
                    )
                )
                _registrar_evento(
                    conexao,
                    actor["email"],
                    "Equipamento cadastrado",
                    "Equipamento incluído pela importação da aba CAL.",
                    registro["numero_equipamento"],
                )
                novos += 1
                continue

            alteracoes = [
                (COLUNAS_EQUIPAMENTO[coluna], existente[coluna], valor)
                for coluna, valor in registro.items()
                if (existente[coluna] or "") != (valor or "")
            ]
            if not alteracoes:
                inalterados += 1
                continue
            conexao.execute(
                update(equipamentos)
                .where(equipamentos.c.codigo_normalizado == codigo)
                .values(**registro, atualizado_em=_agora())
            )
            for campo, antigo, novo in alteracoes:
                conexao.execute(
                    insert(auditoria_alteracoes).values(
                        data_hora=_agora(),
                        usuario=actor["email"],
                        equipamento=registro["numero_equipamento"],
                        codigo_normalizado=codigo,
                        campo=campo,
                        valor_antigo=antigo or "",
                        valor_novo=novo or "",
                        tipo_alteracao="IMPORTACAO",
                    )
                )
            _registrar_evento(
                conexao,
                actor["email"],
                "Equipamento atualizado",
                f"{len(alteracoes)} campo(s) atualizado(s) pela importação da aba CAL.",
                registro["numero_equipamento"],
            )
            atualizados += 1
        _registrar_evento(
            conexao,
            actor["email"],
            "Importação realizada",
            f"Importação concluída: {novos} novo(s), {atualizados} atualizado(s), "
            f"{inalterados} sem alteração.",
        )
    return {
        "novos": novos,
        "atualizados": atualizados,
        "inalterados": inalterados,
    }


def salvar_analise_certificado(
    nome_arquivo: str,
    conteudo_pdf: bytes,
    resultado: dict[str, Any],
    medicoes: pd.DataFrame,
    usuario: str,
) -> int:
    """Grava a análise de um certificado. Exige a permissão
    ``certificados.analisar`` (ADMIN/QUALIDADE); o autor é sempre o usuário
    autenticado validado no banco."""
    if not conteudo_pdf:
        raise ValueError("O certificado PDF está vazio.")
    hash_pdf = hashlib.sha256(conteudo_pdf).hexdigest()
    criterio = str(resultado.get("Critério aplicado", "") or "")
    chave_analise = hashlib.sha256(
        f"{hash_pdf}\0{criterio}".encode("utf-8")
    ).hexdigest()
    resultado_json = pd.DataFrame([resultado]).to_json(
        orient="records",
        force_ascii=False,
        date_format="iso",
    )
    medicoes_json = medicoes.to_json(
        orient="records",
        force_ascii=False,
        date_format="iso",
    )
    inicializar_banco()
    valores = {
        "hash_pdf": hash_pdf,
        "nome_arquivo": str(nome_arquivo),
        "conteudo_pdf": conteudo_pdf,
        "resultado_json": resultado_json,
        "medicoes_json": medicoes_json,
        "usuario": "",  # preenchido com o e-mail validado dentro da transação
        "criado_em": _agora(),
    }

    def registro_inalterado(registro) -> bool:
        return all(
            registro[campo] == valor
            for campo, valor in valores.items()
            if campo != "criado_em"
        )

    try:
        with _engine().begin() as conexao:
            actor = exigir_permissao(conexao, usuario, "certificados.analisar")
            valores["usuario"] = actor["email"]
            existente = conexao.execute(
                select(certificados).where(
                    certificados.c.chave_analise == chave_analise
                )
            ).mappings().first()
            if existente is not None:
                if registro_inalterado(existente):
                    return int(existente["id"])
                conexao.execute(
                    update(certificados)
                    .where(certificados.c.id == existente["id"])
                    .values(**valores)
                )
                return int(existente["id"])

            chave = conexao.execute(
                insert(certificados).values(
                    chave_analise=chave_analise,
                    **valores,
                )
            )
            return int(chave.inserted_primary_key[0])
    except IntegrityError:
        with _engine().begin() as conexao:
            existente = conexao.execute(
                select(certificados).where(
                    certificados.c.chave_analise == chave_analise
                )
            ).mappings().first()
            if existente is None:
                raise
            if registro_inalterado(existente):
                return int(existente["id"])
            conexao.execute(
                update(certificados)
                .where(certificados.c.id == existente["id"])
                .values(**valores)
            )
            return int(existente["id"])


def listar_analises_certificados(usuario: str, limite: int = 100) -> pd.DataFrame:
    if limite < 1:
        raise ValueError("O limite de análises deve ser maior que zero.")
    inicializar_banco()
    with _engine().connect() as conexao:
        exigir_permissao(conexao, usuario, "certificados.ver")
        return pd.read_sql(
            select(
                certificados.c.id,
                certificados.c.nome_arquivo.label("Arquivo"),
                certificados.c.usuario.label("Analisado por"),
                certificados.c.criado_em.label("Data/Hora"),
                certificados.c.resultado_json,
            )
            .order_by(certificados.c.criado_em.desc())
            .limit(limite),
            conexao,
        )


def carregar_analise_certificado(analise_id: int, usuario: str) -> dict[str, Any]:
    inicializar_banco()
    with _engine().connect() as conexao:
        exigir_permissao(conexao, usuario, "certificados.ver")
        registro = conexao.execute(
            select(
                certificados.c.nome_arquivo,
                certificados.c.conteudo_pdf,
                certificados.c.resultado_json,
                certificados.c.medicoes_json,
            ).where(certificados.c.id == analise_id)
        ).mappings().first()
    if registro is None:
        raise ValueError("A análise de certificado selecionada não existe.")
    return {
        "nome_arquivo": registro["nome_arquivo"],
        "conteudo_pdf": bytes(registro["conteudo_pdf"]),
        "resultado": json.loads(registro["resultado_json"])[0],
        "medicoes": pd.DataFrame(json.loads(registro["medicoes_json"])),
    }


def carregar_equipamentos(usuario: str) -> pd.DataFrame:
    inicializar_banco()
    with _engine().connect() as conexao:
        exigir_permissao(conexao, usuario, "calibracao.ver")
        registros = pd.read_sql(
            select(
                equipamentos.c.codigo_normalizado,
                *[equipamentos.c[coluna] for coluna in COLUNAS_EQUIPAMENTO],
            ).order_by(equipamentos.c.numero_equipamento),
            conexao,
        )
    registros = registros.rename(
        columns={
            **{coluna: rotulo for coluna, rotulo in COLUNAS_EQUIPAMENTO.items()},
            "codigo_normalizado": "Código Normalizado",
        }
    )
    if "Próxima Calibração" in registros:
        registros["Próxima Calibração"] = pd.to_datetime(
            registros["Próxima Calibração"],
            errors="coerce",
        )
        registros["Dias Restantes"] = (
            registros["Próxima Calibração"].dt.normalize()
            - pd.Timestamp(date.today())
        ).dt.days.astype("Int64")
        from core.calibration_management import classificar_vencimento

        registros["Status Calibração"] = registros["Próxima Calibração"].apply(
            classificar_vencimento
        )
    return registros


def resumir_equipamentos() -> tuple[int, int]:
    inicializar_banco()
    with _engine().connect() as conexao:
        registros = pd.read_sql(
            select(equipamentos.c.proxima_calibracao),
            conexao,
        )
    if registros.empty:
        return 0, 0

    from core.calibration_management import classificar_vencimento

    status = registros["proxima_calibracao"].apply(classificar_vencimento)
    return len(registros), int(status.eq("VENCIDO").sum())


def carregar_auditoria_alteracoes(
    usuario: str,
    limite: int = 51,
    deslocamento: int = 0,
) -> pd.DataFrame:
    validar_paginacao(limite, deslocamento)
    inicializar_banco()
    with _engine().connect() as conexao:
        exigir_permissao(conexao, usuario, "auditoria.ver")
        return pd.read_sql(
            select(
                auditoria_alteracoes.c.data_hora.label("Data/Hora"),
                auditoria_alteracoes.c.usuario.label("Usuário"),
                auditoria_alteracoes.c.equipamento.label("Equipamento"),
                auditoria_alteracoes.c.campo.label("Campo Alterado"),
                auditoria_alteracoes.c.valor_antigo.label("Valor Antigo"),
                auditoria_alteracoes.c.valor_novo.label("Valor Novo"),
                auditoria_alteracoes.c.tipo_alteracao.label("Tipo de Alteração"),
            )
            .order_by(
                auditoria_alteracoes.c.data_hora.desc(),
                auditoria_alteracoes.c.id.desc(),
            )
            .limit(limite)
            .offset(deslocamento),
            conexao,
        )


def carregar_historico_equipamento(codigo: str, usuario: str) -> pd.DataFrame:
    inicializar_banco()
    codigo = normalizar_codigo(codigo)
    with _engine().connect() as conexao:
        exigir_permissao(conexao, usuario, "calibracao.ver")
        alteracoes = pd.read_sql(
            select(
                auditoria_alteracoes.c.data_hora.label("Data"),
                auditoria_alteracoes.c.usuario.label("Usuário"),
                auditoria_alteracoes.c.campo.label("Campo"),
                auditoria_alteracoes.c.valor_antigo.label("Valor Anterior"),
                auditoria_alteracoes.c.valor_novo.label("Valor Novo"),
            )
            .where(auditoria_alteracoes.c.codigo_normalizado == codigo)
            .order_by(auditoria_alteracoes.c.data_hora.desc()),
            conexao,
        )
        eventos = pd.read_sql(
            select(
                auditoria_eventos.c.data_hora.label("Data"),
                auditoria_eventos.c.usuario.label("Usuário"),
                auditoria_eventos.c.tipo_evento.label("Campo"),
                auditoria_eventos.c.descricao.label("Valor Novo"),
                auditoria_eventos.c.equipamento.label("Equipamento"),
            )
            .where(
                auditoria_eventos.c.codigo_normalizado == codigo,
                ~auditoria_eventos.c.tipo_evento.in_(
                    ("Equipamento cadastrado", "Equipamento atualizado")
                ),
            )
            .order_by(auditoria_eventos.c.data_hora.desc()),
            conexao,
        )
    if not eventos.empty:
        eventos["Valor Anterior"] = ""
        eventos = eventos[
            ["Data", "Usuário", "Campo", "Valor Anterior", "Valor Novo"]
        ]
    else:
        eventos = pd.DataFrame(
            columns=[
                "Data",
                "Usuário",
                "Campo",
                "Valor Anterior",
                "Valor Novo",
            ]
        )
    historico = pd.concat([alteracoes, eventos], ignore_index=True)
    return historico.sort_values("Data", ascending=False, kind="stable")


def carregar_auditoria_eventos(
    usuario: str,
    limite: int = 51,
    deslocamento: int = 0,
) -> pd.DataFrame:
    validar_paginacao(limite, deslocamento)
    inicializar_banco()
    with _engine().connect() as conexao:
        exigir_permissao(conexao, usuario, "auditoria.ver")
        return pd.read_sql(
            select(
                auditoria_eventos.c.data_hora.label("Data/Hora"),
                auditoria_eventos.c.usuario.label("Usuário"),
                auditoria_eventos.c.tipo_evento.label("Tipo de Evento"),
                auditoria_eventos.c.descricao.label("Descrição"),
                auditoria_eventos.c.equipamento.label("Equipamento"),
            )
            .order_by(
                auditoria_eventos.c.data_hora.desc(),
                auditoria_eventos.c.id.desc(),
            )
            .limit(limite)
            .offset(deslocamento),
            conexao,
        )


def _metadados_exportacao(
    dataframe: pd.DataFrame,
    contexto: Mapping[str, Any] | None = None,
) -> pd.DataFrame:
    linhas = [
        (
            "Gerado em",
            datetime.now(APPLICATION_TIMEZONE).isoformat(timespec="seconds"),
        ),
        ("Registros exportados", len(dataframe)),
    ]
    if contexto:
        linhas.extend(
            (str(chave), str(valor).replace("\r", " ").replace("\n", " "))
            for chave, valor in contexto.items()
        )
    return pd.DataFrame(linhas, columns=["Informação", "Valor"])


def exportar_dataframe_excel(
    dataframe: pd.DataFrame,
    nome_aba: str,
    contexto: Mapping[str, Any] | None = None,
    ajustar_largura: bool = False,
) -> bytes:
    from io import BytesIO

    dataframe_excel = dataframe.copy()
    fuso_local = APPLICATION_TIMEZONE
    caracteres_xml_invalidos = re.compile(r"[\x00-\x08\x0B\x0C\x0E-\x1F]")
    for coluna in dataframe_excel.columns:
        valores = dataframe_excel[coluna]
        if isinstance(valores.dtype, pd.DatetimeTZDtype):
            dataframe_excel[coluna] = valores.dt.tz_convert(
                fuso_local
            ).dt.tz_localize(None)
        dataframe_excel[coluna] = dataframe_excel[coluna].map(
            lambda valor: (
                valor.astimezone(fuso_local).replace(tzinfo=None)
                if isinstance(valor, datetime) and valor.tzinfo is not None
                else caracteres_xml_invalidos.sub("", valor)
                if isinstance(valor, str)
                else valor
            )
        )

    buffer = BytesIO()
    nome_aba = nome_aba.strip()[:31] or "Dados"
    nome_contexto = "Metadados" if nome_aba.casefold() == "contexto" else "Contexto"
    with pd.ExcelWriter(buffer, engine="openpyxl") as escritor:
        dataframe_excel.to_excel(
            escritor,
            sheet_name=nome_aba,
            index=False,
        )
        planilha = escritor.sheets[nome_aba]
        planilha.freeze_panes = "A2"
        if dataframe_excel.shape[1]:
            planilha.auto_filter.ref = planilha.dimensions
        if ajustar_largura:
            for coluna in planilha.columns:
                letra = coluna[0].column_letter
                largura = max(
                    (len(str(celula.value or "")) for celula in coluna),
                    default=10,
                )
                planilha.column_dimensions[letra].width = min(
                    max(largura + 2, 12),
                    48,
                )
        metadados = _metadados_exportacao(dataframe_excel, contexto)
        metadados.to_excel(
            escritor,
            sheet_name=nome_contexto,
            index=False,
        )
        escritor.sheets[nome_contexto].freeze_panes = "A2"
        escritor.sheets[nome_contexto].column_dimensions["A"].width = 28
        escritor.sheets[nome_contexto].column_dimensions["B"].width = 60
    return buffer.getvalue()


def exportar_dataframe_csv(
    dataframe: pd.DataFrame,
    contexto: Mapping[str, Any] | None = None,
) -> bytes:
    metadados = _metadados_exportacao(dataframe, contexto)
    linhas_contexto = [
        "# Exportação QMAX",
        *(
            f"# {linha['Informação']}: {linha['Valor']}"
            for linha in metadados.to_dict(orient="records")
        ),
        "",
    ]
    conteudo = "\n".join(linhas_contexto) + dataframe.to_csv(index=False)
    return conteudo.encode("utf-8-sig")


__all__ = [
    "PAPEIS_AUDITORIA",
    "PERFIS_USUARIO",
    "STATUS_USUARIO",
    "aprovar_solicitacao",
    "autenticar_usuario",
    "alterar_perfil_usuario",
    "carregar_analise_certificado",
    "carregar_auditoria_alteracoes",
    "carregar_auditoria_eventos",
    "carregar_equipamentos",
    "carregar_historico_equipamento",
    "criar_usuario",
    "exportar_dataframe_csv",
    "exportar_dataframe_excel",
    "perfil_autorizado",
    "importar_equipamentos",
    "inicializar_banco",
    "listar_analises_certificados",
    "listar_usuarios_para_responsaveis",
    "listar_usuarios",
    "migrar_administrador_sqlite",
    "normalizar_codigo",
    "provisionar_administrador",
    "redefinir_senha_administrador",
    "registrar_auditoria",
    "registrar_evento",
    "rejeitar_solicitacao",
    "salvar_analise_certificado",
    "usuario_ativo",
]
