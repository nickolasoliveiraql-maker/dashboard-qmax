import argparse

from sqlalchemy.exc import SQLAlchemyError

from database.calibration_store import (
    LEGACY_DATABASE_PATH,
    _url_configurada,
    migrar_administrador_sqlite,
)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Migra uma conta ADMIN ativa de um SQLite para o banco configurado."
    )
    parser.add_argument(
        "--source",
        type=str,
        default=str(LEGACY_DATABASE_PATH),
        help="Caminho do banco SQLite antigo (padrão: database/calibracao.db).",
    )
    parser.add_argument(
        "--email",
        help="E-mail do administrador; se omitido, será solicitado.",
    )
    argumentos = parser.parse_args()

    try:
        database_url = _url_configurada()
        if not database_url.startswith("postgresql+psycopg://"):
            raise SystemExit(
                "O banco de destino precisa ser PostgreSQL. Configure a URL "
                "compartilhada antes de executar a migração."
            )
        email = argumentos.email or input("E-mail do administrador antigo: ").strip()
        print(f"Origem SQLite: {argumentos.source}")
        print("Destino: banco PostgreSQL configurado (URL não exibida).")
        confirmacao = input(
            f"Migrar o administrador {email} mantendo a senha atual? (s/N): "
        ).strip().casefold()
        if confirmacao not in {"s", "sim"}:
            raise SystemExit("Migração cancelada.")
        migrar_administrador_sqlite(
            argumentos.source,
            email,
            database_url=database_url,
        )
    except (ValueError, OSError) as erro:
        raise SystemExit(f"Não foi possível migrar o administrador: {erro}") from erro
    except SQLAlchemyError:
        raise SystemExit(
            "Não foi possível acessar o banco de destino. Confira localmente "
            "a URL e a conexão com o PostgreSQL."
        ) from None
    print("Administrador migrado. A senha atual continua válida.")


if __name__ == "__main__":
    main()
