"""Usuários, autenticação e controle de acesso (RBAC) do SGQ.

Módulo central de identidade, desacoplado da Calibração. A tabela física
continua se chamando ``cal_usuarios`` por compatibilidade com bancos em
produção.

Permissões: as regras de negócio pedem uma permissão nomeada
(``exigir_permissao(conexao, email, "cn.editar")``) em vez de listar perfis.
A matriz ``PERMISSOES`` é o único lugar que diz quais perfis têm cada
permissão.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from functools import lru_cache
import logging
from pathlib import Path
import re
from typing import Any, Mapping

import bcrypt
import pandas as pd
from sqlalchemy import (
    Column,
    DateTime,
    Index,
    Integer,
    String,
    Table,
    func,
    insert,
    select,
    update,
)
from sqlalchemy.exc import IntegrityError

from core.business_rules import PERFIS_SISTEMA, perfil_permitido
from core.time_utils import agora_utc
from database.audit_store import (
    ENTIDADE_USUARIO,
    MODULO_ACESSO,
    TIPO_EVENTO,
    auditoria,
    registrar_evento_conexao,
)
from database.engine import inicializar_esquema, metadata, obter_engine
from database.legado import ler_administrador


logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Perfis, status e permissões
# ---------------------------------------------------------------------------

PERFIS_USUARIO = PERFIS_SISTEMA  # ("ADMIN", "QUALIDADE", "LEITOR")
STATUS_USUARIO = ("PENDENTE", "ATIVO", "REJEITADO", "INATIVO")

_ADMIN = frozenset({"ADMIN"})
_GESTAO = frozenset({"ADMIN", "QUALIDADE"})
_TODOS = frozenset(PERFIS_USUARIO)

# Perfis que podem consultar auditoria e operar cadastros (nome histórico).
PAPEIS_AUDITORIA = set(_GESTAO)

PERMISSOES: Mapping[str, frozenset[str]] = {
    # Administração e auditoria
    "usuarios.administrar": _ADMIN,
    "usuarios.listar_responsaveis": _GESTAO,
    "auditoria.ver": _GESTAO,
    "auditoria.ver_global": _ADMIN,
    "eventos.registrar": _GESTAO,
    "notificacoes.ver_todas": _ADMIN,
    # Calibração
    "calibracao.ver": _TODOS,
    "calibracao.importar": _GESTAO,
    "calibracao.editar": _GESTAO,  # cadastro/edição de um equipamento
    "certificados.ver": _TODOS,
    "certificados.analisar": _GESTAO,
    # MSA (EAGP_4-3_CS_07): matriz de estudos dentro da Calibração.
    "msa.ver": _TODOS,
    "msa.editar": _GESTAO,
    "msa.importar": _GESTAO,
    # Gestão de CN's
    "cn.ver": _TODOS,
    "cn.editar": _GESTAO,
    "cn.importar": _GESTAO,
    "cn.administrar": _ADMIN,
    "cn.backup": _ADMIN,
    "cn.etapa.atualizar": _TODOS,
    "cn.confirmar": _TODOS,
    "cn.cadastros.editar": _GESTAO,
    "cn.responsaveis.editar": _GESTAO,
    "cn.responsaveis.administrar": _ADMIN,
    # Cadastros mestres (md_*). Custo padrão do PN é restrito à gestão.
    "cadastros.ver": _TODOS,
    "cadastros.editar": _GESTAO,
    "cadastros.custos.ver": _GESTAO,
    "cadastros.importar": _ADMIN,  # carga inicial única (planilha)
    # Sincronização periódica com a exportação do RH (aba MO).
    "colaboradores.sincronizar": _GESTAO,
    # Cartões Q-MAX (Conectados com a Qualidade).
    "cartoes.ver": _TODOS,
    "cartoes.editar": _GESTAO,
    "cartoes.importar": _ADMIN,  # importação única do histórico do Forms
    # Kaizen da equipe da Qualidade.
    "kaizen.ver": _TODOS,
    "kaizen.editar": _GESTAO,
    # FTQ (exportação do sistema de teste).
    "ftq.ver": _TODOS,
    "ftq.importar": _GESTAO,  # recorrente, com deduplicação
    "ftq.sanear": _GESTAO,
    "ftq.ver_operador": _GESTAO,  # nome de quem errou (LGPD): só gestão
    "ftq.contencao": _GESTAO,  # abrir/encerrar contenção de surto
    # Curva de Arranque da Qualidade (EAEW_0-3_CS_POR_00-51).
    "arranque.ver": _TODOS,
    "arranque.editar": _GESTAO,
    # Dashboards alimentados por planilha
    "acoes.importar": _GESTAO,
    "custos.importar": _GESTAO,
    # Custos da não Qualidade (lançamentos nativos e etapas da DPE).
    "custos.ver": _TODOS,
    "custos.editar": _GESTAO,
    "organograma.importar": _GESTAO,
    "organograma.ver": _TODOS,
    "organograma.editar": _GESTAO,
    "target.importar": _GESTAO,
}

# Bloqueio de força bruta no login.
LIMITE_TENTATIVAS_LOGIN = 5
JANELA_BLOQUEIO_LOGIN = timedelta(minutes=15)
EVENTO_LOGIN_OK = "Login realizado"
EVENTO_LOGIN_FALHO = "Tentativa de login inválida"
EVENTO_LOGIN_BLOQUEADO = "Login bloqueado"
TAMANHO_MINIMO_MOTIVO = 5


class LoginBloqueadoError(ValueError):
    """Excesso de tentativas inválidas para o e-mail informado."""


usuarios = Table(
    "cal_usuarios",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("nome", String(200), nullable=False),
    Column("email", String(320), nullable=False, unique=True),
    Column("senha_hash", String(200), nullable=False),
    Column("perfil", String(30), nullable=False),
    Column("status", String(20), nullable=False),
    Column("criado_em", DateTime(timezone=True), nullable=False),
    Column("aprovado_por", String(320)),
    Column("aprovado_em", DateTime(timezone=True)),
)
Index(
    "ix_cal_usuarios_status_criado",
    usuarios.c.status,
    usuarios.c.criado_em,
)


# ---------------------------------------------------------------------------
# Utilitários
# ---------------------------------------------------------------------------


def normalizar_email(email: str) -> str:
    return email.strip().casefold()


def validar_email(email: str) -> str:
    email_normalizado = normalizar_email(email)
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email_normalizado):
        raise ValueError("Informe um endereço de e-mail válido.")
    return email_normalizado


def validar_motivo(motivo: Any) -> str:
    texto = str(motivo or "").strip()
    if len(texto) < TAMANHO_MINIMO_MOTIVO:
        raise ValueError(
            f"Informe o motivo da alteração (mínimo {TAMANHO_MINIMO_MOTIVO} caracteres)."
        )
    return texto


def _hash_senha(senha: str) -> str:
    senha_bytes = senha.encode("utf-8")
    if len(senha) < 12:
        raise ValueError("A senha deve ter pelo menos 12 caracteres.")
    if len(senha_bytes) > 72:
        raise ValueError("A senha não pode exceder 72 bytes.")
    return bcrypt.hashpw(
        senha_bytes,
        bcrypt.gensalt(rounds=12),
    ).decode("ascii")


@lru_cache(maxsize=1)
def _hash_fantasma() -> bytes:
    # Usado quando o e-mail não existe, para que o tempo de resposta do login
    # seja o mesmo de um e-mail cadastrado (evita enumeração de contas).
    return bcrypt.hashpw(b"sgq-senha-fantasma", bcrypt.gensalt(rounds=12))


def _usuario_publico(usuario: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "id": usuario["id"],
        "nome": usuario["nome"],
        "email": usuario["email"],
        "perfil": usuario["perfil"],
    }


def _evento_acesso(
    conexao: Any,
    usuario: str,
    tipo_evento: str,
    descricao: str,
    *,
    alvo: str = "",
    motivo: str = "",
) -> None:
    """Evento do módulo ACESSO; ``alvo`` é o e-mail do usuário afetado
    (padrão: o próprio autor)."""
    registrar_evento_conexao(
        conexao,
        usuario,
        tipo_evento,
        descricao,
        modulo=MODULO_ACESSO,
        entidade_tipo=ENTIDADE_USUARIO,
        entidade_id=alvo or usuario,
        motivo=motivo,
    )


# ---------------------------------------------------------------------------
# Autorização
# ---------------------------------------------------------------------------


def perfis_da_permissao(permissao: str) -> frozenset[str]:
    try:
        return PERMISSOES[permissao]
    except KeyError as erro:
        raise ValueError(f"Permissão desconhecida: {permissao!r}.") from erro


def tem_permissao(usuario: Any, permissao: str) -> bool:
    """Verificação para a interface (não substitui a checagem no servidor)."""
    perfis = perfis_da_permissao(permissao)
    perfil = (
        usuario.get("perfil")
        if isinstance(usuario, Mapping)
        else getattr(usuario, "perfil", None)
    )
    return perfil_permitido(perfil, set(perfis))


def perfil_autorizado(usuario: Any, perfis: set[str]) -> bool:
    if isinstance(usuario, dict):
        return perfil_permitido(usuario.get("perfil"), perfis)
    return perfil_permitido(getattr(usuario, "perfil", None), perfis)


def exigir_perfil(conexao: Any, email: str, perfis: set[str] | frozenset[str]) -> Any:
    usuario = conexao.execute(
        select(usuarios).where(usuarios.c.email == normalizar_email(email))
    ).mappings().first()
    if usuario is None or usuario["status"] != "ATIVO":
        raise PermissionError("Usuário não autenticado ou inativo.")
    if usuario["perfil"] not in perfis:
        raise PermissionError("Seu perfil não tem permissão para esta operação.")
    return usuario


def exigir_permissao(conexao: Any, email: str, permissao: str) -> Any:
    return exigir_perfil(conexao, email, perfis_da_permissao(permissao))


def _contar_admins_ativos(conexao: Any) -> int:
    return int(
        conexao.execute(
            select(func.count())
            .select_from(usuarios)
            .where(usuarios.c.perfil == "ADMIN", usuarios.c.status == "ATIVO")
        ).scalar_one()
    )


# ---------------------------------------------------------------------------
# Cadastro e provisionamento
# ---------------------------------------------------------------------------


def criar_usuario(nome: str, email: str, senha: str) -> int:
    nome = nome.strip()
    email = validar_email(email)
    if not nome:
        raise ValueError("Informe o nome do usuário.")
    inicializar_esquema()
    hash_senha = _hash_senha(senha)
    with obter_engine().begin() as conexao:
        try:
            resultado = conexao.execute(
                insert(usuarios).values(
                    nome=nome,
                    email=email,
                    senha_hash=hash_senha,
                    perfil="LEITOR",
                    status="PENDENTE",
                    criado_em=agora_utc(),
                )
            )
        except IntegrityError as erro:
            raise ValueError("Já existe uma conta ou solicitação para esse e-mail.") from erro
        _evento_acesso(
            conexao,
            email,
            "Solicitação de acesso",
            f"Solicitação de acesso criada para {email}.",
        )
        return int(resultado.inserted_primary_key[0])


def provisionar_administrador(
    nome: str,
    email: str,
    senha: str,
    database_url: str | None = None,
) -> None:
    nome = nome.strip()
    email = validar_email(email)
    if not nome:
        raise ValueError("Informe o nome do administrador.")
    inicializar_esquema(database_url)
    hash_senha = _hash_senha(senha)
    with obter_engine(database_url).begin() as conexao:
        if conexao.execute(select(usuarios.c.id).limit(1)).first() is not None:
            raise ValueError(
                "Já existe um usuário. O administrador inicial só pode ser criado "
                "quando o cadastro estiver vazio."
            )
        conexao.execute(
            insert(usuarios).values(
                nome=nome,
                email=email,
                senha_hash=hash_senha,
                perfil="ADMIN",
                status="ATIVO",
                criado_em=agora_utc(),
                aprovado_por=email,
                aprovado_em=agora_utc(),
            )
        )
        _evento_acesso(
            conexao,
            email,
            "Administrador inicial provisionado",
            f"Conta de administrador inicial criada para {email}.",
        )


def migrar_administrador_sqlite(
    caminho_origem: str | Path,
    email: str,
    database_url: str | None = None,
) -> None:
    email = validar_email(email)
    usuario_origem = ler_administrador(caminho_origem, email)

    if usuario_origem is None:
        raise ValueError(
            f"Não foi encontrado cadastro para {email} no banco de origem."
        )
    if (
        str(usuario_origem["perfil"]).upper() != "ADMIN"
        or str(usuario_origem["status"]).upper() != "ATIVO"
    ):
        raise ValueError(
            "A conta de origem precisa ser um administrador ativo."
        )
    senha_hash = str(usuario_origem["senha_hash"])
    if len(senha_hash) != 60 or not senha_hash.startswith(
        ("$2a$", "$2b$", "$2y$")
    ):
        raise ValueError("A conta de origem não possui um hash de senha válido.")

    def converter_data(valor: Any, campo: str) -> datetime | None:
        if valor is None:
            return None
        try:
            data = (
                valor
                if isinstance(valor, datetime)
                else datetime.fromisoformat(str(valor))
            )
        except ValueError as erro:
            raise ValueError(
                f"A data {campo} do administrador de origem é inválida."
            ) from erro
        if data.tzinfo is None:
            return data.replace(tzinfo=timezone.utc)
        return data

    criado_em = converter_data(usuario_origem["criado_em"], "criado_em")
    if criado_em is None:
        raise ValueError("A conta de origem não possui data de criação.")
    aprovado_em = converter_data(usuario_origem["aprovado_em"], "aprovado_em")

    inicializar_esquema(database_url)
    with obter_engine(database_url).begin() as conexao:
        administrador_ativo = conexao.execute(
            select(usuarios.c.id).where(
                usuarios.c.perfil == "ADMIN",
                usuarios.c.status == "ATIVO",
            ).limit(1)
        ).first()
        if administrador_ativo is not None:
            raise ValueError(
                "Já existe um administrador ativo no banco de destino; "
                "nenhuma conta foi migrada."
            )
        usuario_existente = conexao.execute(
            select(usuarios.c.id).where(usuarios.c.email == email)
        ).first()
        if usuario_existente is not None:
            raise ValueError(
                "Já existe uma conta com esse e-mail no banco de destino; "
                "use o fluxo de recuperação em vez de sobrescrevê-la."
            )
        conexao.execute(
            insert(usuarios).values(
                nome=usuario_origem["nome"],
                email=email,
                senha_hash=senha_hash,
                perfil="ADMIN",
                status="ATIVO",
                criado_em=criado_em,
                aprovado_por=usuario_origem["aprovado_por"] or email,
                aprovado_em=aprovado_em or agora_utc(),
            )
        )
        _evento_acesso(
            conexao,
            email,
            "Administrador migrado do SQLite",
            f"Conta de administrador {email} migrada do banco SQLite legado.",
        )


def recuperar_primeiro_administrador(
    nome: str,
    email: str,
    senha: str,
    database_url: str | None = None,
) -> None:
    nome = nome.strip()
    email = validar_email(email)
    if not nome:
        raise ValueError("Informe o nome do administrador.")
    hash_senha = _hash_senha(senha)
    inicializar_esquema(database_url)
    with obter_engine(database_url).begin() as conexao:
        administrador_ativo = conexao.execute(
            select(usuarios.c.id).where(
                usuarios.c.perfil == "ADMIN",
                usuarios.c.status == "ATIVO",
            ).limit(1)
        ).first()
        if administrador_ativo is not None:
            raise ValueError(
                "Já existe um administrador ativo. Use o fluxo normal de "
                "redefinição de senha ou aprovação."
            )

        usuario = conexao.execute(
            select(usuarios.c.id).where(usuarios.c.email == email)
        ).first()
        if usuario is None:
            raise ValueError(
                "Não existe cadastro para esse e-mail. Se o banco estiver vazio, "
                "use database.provision_calibration_admin."
            )

        agora = agora_utc()
        conexao.execute(
            update(usuarios)
            .where(usuarios.c.id == usuario.id)
            .values(
                nome=nome,
                senha_hash=hash_senha,
                perfil="ADMIN",
                status="ATIVO",
                aprovado_por=email,
                aprovado_em=agora,
            )
        )
        _evento_acesso(
            conexao,
            email,
            "Primeiro administrador recuperado",
            f"Conta {email} promovida a ADMIN e senha redefinida.",
        )


def redefinir_senha_administrador(
    email: str,
    senha: str,
    solicitante: str,
) -> None:
    email = validar_email(email)
    hash_senha = _hash_senha(senha)
    inicializar_esquema()
    with obter_engine().begin() as conexao:
        exigir_permissao(conexao, solicitante, "usuarios.administrar")
        administrador = conexao.execute(
            select(usuarios.c.id).where(
                usuarios.c.email == email,
                usuarios.c.perfil == "ADMIN",
                usuarios.c.status == "ATIVO",
            )
        ).first()
        if administrador is None:
            raise ValueError("Não foi encontrado um administrador ativo com esse e-mail.")
        conexao.execute(
            update(usuarios)
            .where(usuarios.c.id == administrador.id)
            .values(senha_hash=hash_senha)
        )
        _evento_acesso(
            conexao,
            email,
            "Senha de administrador redefinida",
            "A senha do administrador foi redefinida pelo utilitário local.",
        )


# ---------------------------------------------------------------------------
# Autenticação e sessão
# ---------------------------------------------------------------------------


def _login_bloqueado(conexao: Any, email: str, agora: datetime) -> bool:
    def _eventos_login(tipo: str) -> list[Any]:
        return [
            auditoria.c.usuario == email,
            auditoria.c.campo == tipo,
            auditoria.c.tipo_alteracao == TIPO_EVENTO,
        ]

    ultimo_sucesso = conexao.execute(
        select(func.max(auditoria.c.data_hora)).where(
            *_eventos_login(EVENTO_LOGIN_OK)
        )
    ).scalar_one_or_none()
    inicio = agora - JANELA_BLOQUEIO_LOGIN
    filtros = [
        *_eventos_login(EVENTO_LOGIN_FALHO),
        auditoria.c.data_hora >= inicio,
    ]
    if ultimo_sucesso is not None:
        filtros.append(auditoria.c.data_hora > ultimo_sucesso)
    falhas = conexao.execute(
        select(func.count()).select_from(auditoria).where(*filtros)
    ).scalar_one()
    return int(falhas) >= LIMITE_TENTATIVAS_LOGIN


def autenticar_usuario(email: str, senha: str) -> dict[str, Any] | None:
    """Retorna o usuário autenticado ou ``None`` para credenciais inválidas.

    Levanta ``LoginBloqueadoError`` após ``LIMITE_TENTATIVAS_LOGIN`` falhas
    em ``JANELA_BLOQUEIO_LOGIN`` para o mesmo e-mail.
    """
    email = validar_email(email)
    inicializar_esquema()
    bloqueado = False
    resultado: dict[str, Any] | None = None
    with obter_engine().begin() as conexao:
        if _login_bloqueado(conexao, email, agora_utc()):
            bloqueado = True
            _evento_acesso(
                conexao,
                email,
                EVENTO_LOGIN_BLOQUEADO,
                "Login recusado por excesso de tentativas inválidas.",
            )
        else:
            usuario = conexao.execute(
                select(usuarios).where(usuarios.c.email == email)
            ).mappings().first()
            senha_bytes = senha.encode("utf-8")
            hash_referencia = (
                usuario["senha_hash"].encode("ascii")
                if usuario is not None
                else _hash_fantasma()
            )
            senha_valida = len(senha_bytes) <= 72 and bcrypt.checkpw(
                senha_bytes, hash_referencia
            )
            if usuario is None or not senha_valida or usuario["status"] != "ATIVO":
                _evento_acesso(
                    conexao,
                    email,
                    EVENTO_LOGIN_FALHO,
                    "Credenciais inválidas ou solicitação ainda não aprovada.",
                )
            else:
                _evento_acesso(
                    conexao, email, EVENTO_LOGIN_OK, "Autenticação concluída."
                )
                resultado = _usuario_publico(usuario)
    # O evento de bloqueio já foi gravado; a exceção sai fora da transação.
    if bloqueado:
        raise LoginBloqueadoError(
            "Muitas tentativas inválidas para este e-mail. Aguarde "
            f"{int(JANELA_BLOQUEIO_LOGIN.total_seconds() // 60)} minutos e tente "
            "novamente, ou contate um administrador."
        )
    return resultado


def usuario_ativo(email: str) -> dict[str, Any] | None:
    inicializar_esquema()
    with obter_engine().connect() as conexao:
        usuario = conexao.execute(
            select(usuarios).where(
                usuarios.c.email == normalizar_email(email),
                usuarios.c.status == "ATIVO",
            )
        ).mappings().first()
    if usuario is None:
        return None
    return _usuario_publico(usuario)


def administrador_configurado() -> bool:
    inicializar_esquema()
    with obter_engine().connect() as conexao:
        return _contar_admins_ativos(conexao) > 0


# ---------------------------------------------------------------------------
# Administração de usuários
# ---------------------------------------------------------------------------


def listar_usuarios(solicitante: str, status: str | None = None) -> pd.DataFrame:
    inicializar_esquema()
    consulta = select(
        usuarios.c.id,
        usuarios.c.nome,
        usuarios.c.email,
        usuarios.c.perfil,
        usuarios.c.status,
        usuarios.c.criado_em,
        usuarios.c.aprovado_por,
        usuarios.c.aprovado_em,
    )
    if status is not None:
        if status not in STATUS_USUARIO:
            raise ValueError("Status de usuário inválido.")
        consulta = consulta.where(usuarios.c.status == status)
    with obter_engine().connect() as conexao:
        exigir_permissao(conexao, solicitante, "usuarios.administrar")
        return pd.read_sql(consulta.order_by(usuarios.c.criado_em), conexao)


def listar_usuarios_para_responsaveis(solicitante: str) -> pd.DataFrame:
    inicializar_esquema()
    with obter_engine().connect() as conexao:
        exigir_permissao(conexao, solicitante, "usuarios.listar_responsaveis")
        return pd.read_sql(
            select(
                usuarios.c.nome,
                usuarios.c.email,
                usuarios.c.perfil,
            ).where(
                usuarios.c.status == "ATIVO",
                usuarios.c.perfil.in_(PAPEIS_AUDITORIA),
            ),
            conexao,
        )


def aprovar_solicitacao(
    solicitacao_id: int,
    aprovador: str,
    perfil: str,
) -> None:
    perfil = perfil.strip().upper()
    if perfil not in PERFIS_USUARIO:
        raise ValueError("Perfil de usuário inválido.")
    with obter_engine().begin() as conexao:
        admin = exigir_permissao(conexao, aprovador, "usuarios.administrar")
        solicitacao = conexao.execute(
            select(usuarios).where(
                usuarios.c.id == solicitacao_id,
                usuarios.c.status == "PENDENTE",
            )
        ).mappings().first()
        if solicitacao is None:
            raise ValueError("A solicitação não existe ou já foi processada.")
        conexao.execute(
            update(usuarios)
            .where(usuarios.c.id == solicitacao_id)
            .values(
                perfil=perfil,
                status="ATIVO",
                aprovado_por=admin["email"],
                aprovado_em=agora_utc(),
            )
        )
        _evento_acesso(
            conexao,
            admin["email"],
            "Usuário aprovado",
            f"Usuário {solicitacao['email']} aprovado com perfil {perfil}.",
            alvo=solicitacao["email"],
        )


def rejeitar_solicitacao(solicitacao_id: int, aprovador: str) -> None:
    with obter_engine().begin() as conexao:
        admin = exigir_permissao(conexao, aprovador, "usuarios.administrar")
        solicitacao = conexao.execute(
            select(usuarios).where(
                usuarios.c.id == solicitacao_id,
                usuarios.c.status == "PENDENTE",
            )
        ).mappings().first()
        if solicitacao is None:
            raise ValueError("A solicitação não existe ou já foi processada.")
        conexao.execute(
            update(usuarios)
            .where(usuarios.c.id == solicitacao_id)
            .values(status="REJEITADO")
        )
        _evento_acesso(
            conexao,
            admin["email"],
            "Solicitação rejeitada",
            f"Solicitação de {solicitacao['email']} rejeitada.",
            alvo=solicitacao["email"],
        )


def alterar_perfil_usuario(
    usuario_id: int,
    admin_email: str,
    perfil: str,
    motivo: str,
) -> None:
    perfil = perfil.strip().upper()
    if perfil not in PERFIS_USUARIO:
        raise ValueError("Perfil de usuário inválido.")
    motivo = validar_motivo(motivo)
    with obter_engine().begin() as conexao:
        admin = exigir_permissao(conexao, admin_email, "usuarios.administrar")
        usuario = conexao.execute(
            select(usuarios).where(
                usuarios.c.id == usuario_id,
                usuarios.c.status == "ATIVO",
            )
        ).mappings().first()
        if usuario is None:
            raise ValueError("Usuário ativo não encontrado.")
        if usuario["perfil"] == perfil:
            return
        if usuario["perfil"] == "ADMIN" and _contar_admins_ativos(conexao) <= 1:
            raise ValueError(
                "Não é possível remover o perfil ADMIN do último administrador ativo."
            )
        conexao.execute(
            update(usuarios)
            .where(usuarios.c.id == usuario_id)
            .values(perfil=perfil)
        )
        _evento_acesso(
            conexao,
            admin["email"],
            "Perfil alterado",
            f"Perfil de {usuario['email']} alterado de "
            f"{usuario['perfil']} para {perfil}.",
            alvo=usuario["email"],
            motivo=motivo,
        )


def desativar_usuario(usuario_id: int, admin_email: str, motivo: str) -> None:
    """Revoga o acesso de um usuário ativo (ex.: desligamento). Sem exclusão física."""
    motivo = validar_motivo(motivo)
    with obter_engine().begin() as conexao:
        admin = exigir_permissao(conexao, admin_email, "usuarios.administrar")
        usuario = conexao.execute(
            select(usuarios).where(
                usuarios.c.id == usuario_id,
                usuarios.c.status == "ATIVO",
            )
        ).mappings().first()
        if usuario is None:
            raise ValueError("Usuário ativo não encontrado.")
        if usuario["email"] == admin["email"]:
            raise ValueError("Você não pode desativar a própria conta.")
        if usuario["perfil"] == "ADMIN" and _contar_admins_ativos(conexao) <= 1:
            raise ValueError("Não é possível desativar o último administrador ativo.")
        conexao.execute(
            update(usuarios)
            .where(usuarios.c.id == usuario_id)
            .values(status="INATIVO")
        )
        _evento_acesso(
            conexao,
            admin["email"],
            "Usuário desativado",
            f"Acesso de {usuario['email']} ({usuario['perfil']}) desativado.",
            alvo=usuario["email"],
            motivo=motivo,
        )


def reativar_usuario(usuario_id: int, admin_email: str, motivo: str) -> None:
    motivo = validar_motivo(motivo)
    with obter_engine().begin() as conexao:
        admin = exigir_permissao(conexao, admin_email, "usuarios.administrar")
        usuario = conexao.execute(
            select(usuarios).where(
                usuarios.c.id == usuario_id,
                usuarios.c.status == "INATIVO",
            )
        ).mappings().first()
        if usuario is None:
            raise ValueError("Usuário inativo não encontrado.")
        conexao.execute(
            update(usuarios)
            .where(usuarios.c.id == usuario_id)
            .values(status="ATIVO")
        )
        _evento_acesso(
            conexao,
            admin["email"],
            "Usuário reativado",
            f"Acesso de {usuario['email']} ({usuario['perfil']}) reativado.",
            alvo=usuario["email"],
            motivo=motivo,
        )


__all__ = [
    "EVENTO_LOGIN_BLOQUEADO",
    "EVENTO_LOGIN_FALHO",
    "EVENTO_LOGIN_OK",
    "JANELA_BLOQUEIO_LOGIN",
    "LIMITE_TENTATIVAS_LOGIN",
    "LoginBloqueadoError",
    "PAPEIS_AUDITORIA",
    "PERFIS_USUARIO",
    "PERMISSOES",
    "STATUS_USUARIO",
    "TAMANHO_MINIMO_MOTIVO",
    "administrador_configurado",
    "alterar_perfil_usuario",
    "aprovar_solicitacao",
    "autenticar_usuario",
    "criar_usuario",
    "desativar_usuario",
    "exigir_perfil",
    "exigir_permissao",
    "listar_usuarios",
    "listar_usuarios_para_responsaveis",
    "migrar_administrador_sqlite",
    "normalizar_email",
    "perfil_autorizado",
    "perfis_da_permissao",
    "provisionar_administrador",
    "reativar_usuario",
    "recuperar_primeiro_administrador",
    "redefinir_senha_administrador",
    "rejeitar_solicitacao",
    "tem_permissao",
    "usuario_ativo",
    "usuarios",
    "validar_email",
    "validar_motivo",
]
