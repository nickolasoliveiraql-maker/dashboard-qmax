from __future__ import annotations

import logging
from typing import Any

import streamlit as st


STATUS_CORES = {
    "CONCLUÍDO": "#36a269",
    "EM ANDAMENTO": "#e5a33d",
    "PENDENTE": "#4da3ff",
    "ATRASADO": "#e05252",
    "IMPLEMENTADO": "#36a269",
    "PROGRAMADO": "#e5a33d",
    "VENCIDO": "#e05252",
    "A VENCER": "#e5a33d",
    "NO PRAZO": "#36a269",
    "SEM PRÓXIMA CALIBRAÇÃO": "#95a5a6",
}
STATUS_ICONES = {
    "CONCLUÍDO": "🟢",
    "EM ANDAMENTO": "🟡",
    "PENDENTE": "🔵",
    "ATRASADO": "🔴",
    "IMPLEMENTADO": "🟢",
    "PROGRAMADO": "🟡",
    "VENCIDO": "🔴",
    "A VENCER": "🟡",
    "NO PRAZO": "🟢",
    "SEM PRÓXIMA CALIBRAÇÃO": "⚪",
}
STATUS_ROTULOS = {
    "CONCLUÍDO": "Concluído",
    "EM ANDAMENTO": "Em andamento",
    "PENDENTE": "Pendente",
    "ATRASADO": "Atrasado",
    "IMPLEMENTADO": "Implementado",
    "PROGRAMADO": "Programado",
    "VENCIDO": "Vencido",
    "A VENCER": "A vencer",
    "NO PRAZO": "No prazo",
    "SEM PRÓXIMA CALIBRAÇÃO": "Sem próxima calibração",
}
_ALIASES_STATUS = {
    "IMPLEMENTADA": "IMPLEMENTADO",
    "PROGRAMADA": "PROGRAMADO",
    "ATRASADA": "ATRASADO",
}


def normalizar_status_visual(valor: Any) -> str:
    texto = str(valor).strip()
    if texto.casefold() in {"", "<na>", "nan", "nat", "none"}:
        return ""
    texto = texto.upper()
    return _ALIASES_STATUS.get(texto, texto)


def formatar_status(valor: Any, incluir_icone: bool = False) -> str:
    status = normalizar_status_visual(valor)
    if not status:
        return "Não informado"
    rotulo = STATUS_ROTULOS.get(status, str(valor).strip())
    if incluir_icone and status in STATUS_ICONES:
        return f"{STATUS_ICONES[status]} {rotulo}"
    return rotulo


# Erros cujo texto foi escrito para o usuário (validação de dados e falta de
# permissão). Os demais (banco, rede, bugs) podem expor detalhes internos como
# host, esquema ou SQL, então a tela mostra só uma orientação genérica e o
# detalhe técnico fica no log.
ERROS_EXIBIVEIS = (ValueError, PermissionError)
MENSAGEM_ERRO_INTERNO = "Tente novamente; se persistir, contate o suporte."


def mensagem_erro_operacao(mensagem: str, erro: Exception) -> str:
    if isinstance(erro, ERROS_EXIBIVEIS):
        return f"{mensagem}: {erro}"
    return f"{mensagem}. {MENSAGEM_ERRO_INTERNO}"


def exibir_erro_operacao(
    logger: logging.Logger,
    contexto_log: str,
    mensagem: str,
    erro: Exception,
) -> None:
    logger.exception(contexto_log)
    st.error(mensagem_erro_operacao(mensagem, erro))


def confirmar_acao_sensivel(chave: str, descricao: str) -> bool:
    return st.checkbox(f"Confirmo {descricao}", key=chave)
