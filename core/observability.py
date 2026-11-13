from __future__ import annotations

from functools import wraps
import logging
import time
from typing import Any, Callable, TypeVar

T = TypeVar("T")
logger = logging.getLogger("qmax.performance")


def medir_tempo(nome_operacao: str):
    def decorar(funcao: Callable[..., T]) -> Callable[..., T]:
        @wraps(funcao)
        def envolvida(*args: Any, **kwargs: Any) -> T:
            inicio = time.perf_counter()
            try:
                resultado = funcao(*args, **kwargs)
            except Exception as erro:
                duracao = (time.perf_counter() - inicio) * 1000
                logger.exception(
                    "operacao=%s duracao_ms=%.2f resultado=erro tipo=%s",
                    nome_operacao,
                    duracao,
                    type(erro).__name__,
                )
                raise
            duracao = (time.perf_counter() - inicio) * 1000
            logger.info("operacao=%s duracao_ms=%.2f resultado=ok", nome_operacao, duracao)
            return resultado
        return envolvida
    return decorar
