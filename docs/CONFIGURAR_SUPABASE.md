# Configurar PostgreSQL do Supabase no Streamlit Cloud

O app usa SQLAlchemy e o driver `psycopg` (já listado em `requirements.txt`) para
conectar ao PostgreSQL. As tabelas e atualizações de esquema são criadas pelo
próprio app na primeira inicialização; não é necessário criar tabelas manualmente
no SQL Editor do Supabase.

## 1. Criar o projeto e obter a connection string

1. Crie um projeto no [Supabase](https://supabase.com/dashboard) e guarde a
   senha do banco em um gerenciador de senhas.
2. Abra o projeto e clique em **Connect**.
3. Escolha **Session pooler**. Ele é a opção indicada para um backend persistente
   que precisa de conectividade IPv4, como o Streamlit Community Cloud. Use a
   connection string apresentada pelo painel; não monte o host ou o usuário
   manualmente.
4. Substitua `[YOUR-PASSWORD]` pela senha do banco. Se a senha tiver caracteres
   reservados em URL (por exemplo `@`, `#`, `?`, `&` ou espaços), faça
   percent-encoding desses caracteres ou defina uma senha sem eles.
5. Mantenha TLS habilitado, usando `sslmode=require`. Se a connection string
   copiada já tiver parâmetros na parte depois de `?`, acrescente
   `&sslmode=require`; caso contrário, acrescente `?sslmode=require`.

A connection string tem formato semelhante a este, mas use os valores exatos
fornecidos pelo painel:

```text
postgresql://postgres.PROJECT_REF:SENHA@HOST_DO_POOLER:5432/postgres?sslmode=require
```

Não use a URL do projeto Supabase, a chave `anon`/publishable ou a chave
`service_role` como connection string de banco.

## 2. Configurar os Secrets no Streamlit Cloud

1. Abra a aplicação no Streamlit Community Cloud.
2. Entre em **Manage app → Settings → Secrets** (na primeira publicação, os
   Secrets também podem ser informados em **Advanced settings**).
3. Cole os dois valores abaixo, trocando a URL de exemplo pela connection string
   completa do Supabase:

```toml
QMAX_CALIBRACAO_DATABASE_URL = "postgresql://postgres.PROJECT_REF:SENHA@HOST_DO_POOLER:5432/postgres?sslmode=require"
QMAX_REQUIRE_SHARED_DATABASE = true
```

4. Salve as alterações e aguarde o app reiniciar. A opção
   `QMAX_REQUIRE_SHARED_DATABASE = true` é importante: sem ela, a aplicação
   pode voltar ao SQLite local se a URL estiver ausente, e esse banco não é
   armazenamento persistente confiável no Cloud.

O app aceita URLs iniciadas por `postgresql://` e seleciona o driver
`psycopg` automaticamente. Com o modo obrigatório ligado, o app para com uma
mensagem explícita se a URL estiver faltando ou apontar para SQLite; assim ele
não continua gravando silenciosamente em um banco local temporário.

## 3. Confirmar a conexão antes de cadastrar dados

1. Abra o app após o reinício. Se a URL não estiver válida ou não puder conectar,
   confira os **Logs** em **Manage app**; não cadastre dados até resolver.
2. Na cópia local do projeto, crie `.streamlit/secrets.toml` com os mesmos dois
   valores configurados no Cloud. Não publique esse arquivo. No terminal, a
   partir da raiz do projeto, se já havia um administrador no SQLite antigo,
   migre essa conta para o PostgreSQL antes de criar outra:

   ```powershell
   .\.venv\Scripts\python.exe -m database.migrate_calibration_admin
   ```

   O comando usa `database/calibracao.db` como origem, solicita o e-mail e pede
   confirmação. Ele transfere somente a conta ADMIN ativa e mantém a senha
   atual. Se o SQLite antigo estiver em outro local, informe-o com
   `--source "C:\caminho\calibracao.db"`. A URL local deve apontar para o mesmo
   PostgreSQL usado pelo app no Cloud. Depois da confirmação, entre no app com
   o e-mail e a senha que já usava.

   Se não havia uma conta no SQLite para migrar, crie o primeiro administrador:

   ```powershell
   .\.venv\Scripts\python.exe -m database.provision_calibration_admin
   ```

   Informe nome, e-mail e senha forte do primeiro administrador. Esse comando
   grava a conta diretamente no PostgreSQL do Supabase. Os cadastros auxiliares
   precisarão ser reconstruídos, pois o PostgreSQL novo não contém os registros
   do SQLite antigo.
3. Se o provisionamento informar que já existe um usuário, mas o app disser que
   ainda não há administrador, primeiro confirme que o `.streamlit/secrets.toml`
   local aponta para o mesmo projeto Supabase configurado no Cloud. Se realmente
   não houver ADMIN ativo e o seu e-mail já estiver cadastrado nesse banco, use
   o comando de recuperação abaixo para ativar somente a sua conta e definir uma
   nova senha:

   ```powershell
   .\.venv\Scripts\python.exe -m database.recover_first_admin
   ```

   Informe o e-mail já cadastrado e escolha uma senha forte. A recuperação
   registra a ação na auditoria e recusa executar se encontrar qualquer ADMIN
   ativo. Ela não apaga usuários ou dados. Não compartilhe a connection string
   nem a senha no chat. Se a conta não existir nesse banco, confira a conexão e
   os logs antes de tentar qualquer alteração.
4. Importe a planilha base de CNs ou cadastre uma CN de teste.
5. Abra o app em uma segunda sessão/usuário aprovado e confirme que a CN aparece
   em **Acompanhamento** e no **Dashboard**. As contas e CNs são compartilhadas
   porque usam a mesma URL de banco.
6. Antes de iniciar o uso normal, faça um backup e defina uma rotina de backup do
   projeto/banco no Supabase.

## 4. Sobre os dados que já existiam

Configurar a URL não transfere automaticamente os dados do SQLite para o
PostgreSQL. A inicialização cria as tabelas no banco novo; o comando descrito
acima migra somente a conta ADMIN selecionada, não as demais contas, CNs,
auditorias ou outros dados do banco local. Faça uma exportação/migração planejada
para os demais dados. Se o SQLite antigo não existir mais, recupere os registros
a partir de uma planilha ou backup disponível; cadastros manuais que não estejam
nesses arquivos precisarão ser recriados.

Não coloque a connection string ou senhas em arquivos do repositório. O arquivo
`.streamlit/secrets.toml` local também deve permanecer fora do Git; no Cloud,
guarde os valores somente em **Secrets**.

## Referências oficiais

- [Supabase: Connect to your database](https://supabase.com/docs/guides/database/connecting-to-postgres)
- [Streamlit Community Cloud: Secrets management](https://docs.streamlit.io/deploy/streamlit-community-cloud/deploy-your-app/secrets-management)
