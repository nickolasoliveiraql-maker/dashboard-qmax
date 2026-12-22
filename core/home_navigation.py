PAINEIS = [
    (
        "Custos da não Qualidade",
        "💰",
        "Custos da não Qualidade",
        "Explore lançamentos históricos, despesas por projeto e indicadores de custo.",
    ),
    (
        "Gestão de Calibração",
        "📏",
        "Gestão de Calibração",
        "Acompanhe vencimentos, status, equipamentos e relatórios de calibração.",
    ),
    (
        "Gestão de CN's",
        "📋",
        "Gestão de CN's",
        "Gerencie CNs, etapas, prazos, responsáveis e confirmações em um só lugar.",
    ),
    (
        "⚙ Administração",
        "⚙️",
        "Administração",
        "Mantenha os cadastros mestres compartilhados de CNs.",
    ),
    (
        "Cadastros Mestres",
        "🗂️",
        "Cadastros Mestres",
        "Clientes, projetos, part numbers, linhas, postos, turnos e defeitos.",
    ),
    (
        "Cartões Q-MAX",
        "📝",
        "Cartões Q-MAX",
        "Lance e acompanhe as observações de campo, ações, prazos e cobranças.",
    ),
    (
        "FTQ",
        "🔎",
        "FTQ — First Time Quality",
        "Defeitos do teste por produto, posto, conector e cavidade; surtos e saneamento.",
    ),
]

# Destinos antigos que ainda podem estar na sessão de alguém: levam à tela que
# os substituiu. Os painéis de Excel da qualidade foram retirados (ciclo K2);
# os uploads antigos continuam guardados em ``qmax_historicos``.
REDIRECIONAMENTOS = {
    "Ações da Qualidade": "Cartões Q-MAX",
    "Dashboard Operacional": "Cartões Q-MAX",
    "Visão Executiva Q-MAX": "Cartões Q-MAX",
    "Relatórios": "Cartões Q-MAX",
    "Target Gerência": "Cartões Q-MAX",
    "grupo_qualidade": "Cartões Q-MAX",
    # A análise de PDF virou a aba Certificados da Gestão de Calibração.
    "Certificados de Calibração": "Gestão de Calibração",
    "grupo_calibracao": "Gestão de Calibração",
    # O Organograma virou uma aba da Gestão de CN's.
    "Organograma Semanal": "Gestão de CN's",
    "grupo_confiabilidade": "Gestão de CN's",
}

DESTINOS_VALIDOS = {painel[0] for painel in PAINEIS}
