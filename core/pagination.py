import streamlit as st


PAGE_SIZE = 50
MAX_PAGE_SIZE = 500


def validar_paginacao(limite: int, deslocamento: int) -> None:
    if isinstance(limite, bool) or not isinstance(limite, int):
        raise ValueError("O limite da página deve ser um número inteiro.")
    if limite < 1 or limite > MAX_PAGE_SIZE:
        raise ValueError(
            f"O limite da página deve estar entre 1 e {MAX_PAGE_SIZE}."
        )
    if isinstance(deslocamento, bool) or not isinstance(deslocamento, int):
        raise ValueError("O deslocamento da página deve ser um número inteiro.")
    if deslocamento < 0:
        raise ValueError("O deslocamento da página não pode ser negativo.")


def parametros_paginacao(chave: str) -> tuple[int, int]:
    pagina = st.session_state.setdefault(chave, 1)
    if isinstance(pagina, bool) or not isinstance(pagina, int) or pagina < 1:
        pagina = 1
        st.session_state[chave] = pagina
    return PAGE_SIZE + 1, (pagina - 1) * PAGE_SIZE


def separar_pagina(dataframe):
    tem_proxima = len(dataframe) > PAGE_SIZE
    return dataframe.iloc[:PAGE_SIZE].copy(), tem_proxima


def _mover_pagina(chave: str, deslocamento: int) -> None:
    st.session_state[chave] = max(1, st.session_state[chave] + deslocamento)


def exibir_controles_paginacao(chave: str, tem_proxima: bool) -> None:
    pagina = st.session_state[chave]
    anterior, indicador, proxima = st.columns((1, 2, 1))
    anterior.button(
        "Página anterior",
        disabled=pagina <= 1,
        key=f"{chave}_anterior",
        on_click=_mover_pagina,
        args=(chave, -1),
    )
    indicador.caption(f"Página {pagina} · {PAGE_SIZE} registros por página")
    proxima.button(
        "Próxima página",
        disabled=not tem_proxima,
        key=f"{chave}_proxima",
        on_click=_mover_pagina,
        args=(chave, 1),
    )
