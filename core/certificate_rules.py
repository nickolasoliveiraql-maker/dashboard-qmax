import math


def avaliar_correcao_com_incerteza(
    correcao: float,
    incerteza: float,
    limite_minimo: float | None,
    limite_maximo: float,
    exigir_minimo: bool,
) -> bool | None:
    valores = [correcao, incerteza, limite_maximo]
    if exigir_minimo:
        if limite_minimo is None:
            return None
        valores.append(limite_minimo)

    if not all(math.isfinite(valor) for valor in valores) or incerteza < 0:
        return None

    limite_inferior_valido = (
        limite_minimo is not None
        and limite_minimo <= correcao - incerteza
    )
    return (
        (not exigir_minimo or limite_inferior_valido)
        and correcao + incerteza <= limite_maximo
    )
