import os

# Proteção: os testes nunca devem cair no .streamlit/secrets.toml real (que
# aponta para o banco de produção). Se um teste não configurar a URL, usa um
# SQLite em memória descartável. Testes que precisam de outra URL continuam
# sobrescrevendo com patch.dict(os.environ, ...).
os.environ.setdefault("QMAX_CALIBRACAO_DATABASE_URL", "sqlite:///:memory:")
os.environ.setdefault("QMAX_REQUIRE_SHARED_DATABASE", "false")
