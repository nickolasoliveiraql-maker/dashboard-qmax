from getpass import getpass

from sqlalchemy.exc import SQLAlchemyError

from database.calibration_store import recuperar_primeiro_administrador


def main() -> None:
    print("Recuperação local do primeiro administrador")
    nome = input("Nome: ").strip()
    email = input("E-mail já cadastrado: ").strip()
    senha = getpass("Nova senha (mínimo 12 caracteres): ")
    confirmacao = getpass("Confirme a nova senha: ")
    if senha != confirmacao:
        raise SystemExit("As senhas não coincidem.")
    try:
        recuperar_primeiro_administrador(nome, email, senha)
    except ValueError as erro:
        raise SystemExit(f"Não foi possível recuperar o administrador: {erro}") from erro
    except (OSError, SQLAlchemyError):
        raise SystemExit(
            "Não foi possível acessar o banco configurado. Confira localmente "
            "se a conexão aponta para o mesmo Supabase usado pelo app."
        ) from None
    print("Administrador recuperado. Entre no app com a nova senha.")


if __name__ == "__main__":
    main()
