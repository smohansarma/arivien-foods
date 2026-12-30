"""Generate first-run configuration. Never import another installation's environment."""
import base64
import os
import secrets
from pathlib import Path

os.umask(0o077)
root = Path('.local')
root.mkdir(exist_ok=True)
(root/'runtime').mkdir(exist_ok=True)

def keep(name, value):
    path = root/name
    if not path.exists():
        path.write_text(value)
    return path.read_text().strip()

def secret(name):
    return keep(name, secrets.token_hex(32))

def env(names, **data):
    for name in names.split():
        tmp = root/(name+'.tmp')
        tmp.write_text(''.join(f'{k}={v}\n' for k,v in data.items()))
        tmp.replace(root/(name+'.env'))

for app in ('ap','chat','inventory','invoice','twenty'):
    keep(app+'-password','Af7!'+secrets.token_hex(15))
keep('runtime/twenty','')
env('ap',AP_ENCRYPTION_KEY=secret('ap-key')[:32],AP_JWT_SECRET=secret('ap-jwt'))
db=secret('invoice-db')
env('in-db',MYSQL_DATABASE='ninja',MYSQL_USER='ninja',MYSQL_PASSWORD=db,MYSQL_ROOT_PASSWORD=secret('mysql-root'))
env('in-app',APP_DEBUG='false',APP_ENV='production',APP_NAME='Invoice Ninja',
    APP_KEY='base64:'+base64.b64encode(bytes.fromhex(secret('invoice-key'))).decode(),
    APP_URL='http://localhost:13002',REACT_URL='http://localhost:13002',
    CACHE_DRIVER='file',DB_CONNECTION='mysql',DB_DATABASE='ninja',DB_HOST='db',
    DB_USERNAME='ninja',DB_PASSWORD=db,DB_PORT=3306,IN_PASSWORD_FILE='/run/secrets/admin_password',
    IN_USER_EMAIL='admin@example.test',IS_DOCKER='true',MAIL_ENCRYPTION='null',
    MAIL_FROM_ADDRESS='invoices@example.test',MAIL_FROM_NAME='Invoice Ninja',
    MAIL_HOST='mailpit',MAIL_PORT=1025,MAIL_MAILER='smtp',MULTI_DB_ENABLED='false',
    NINJA_ENVIRONMENT='selfhost',PDF_GENERATOR='snappdf',QUEUE_CONNECTION='database',
    REQUIRE_HTTPS='false',SESSION_DRIVER='file',UPDATE_SECRET=secret('invoice-update'),SENTRY_LARAVEL_DSN='')
db=secret('chat-db')
env('cw-postgres',POSTGRES_DB='chatwoot',POSTGRES_USER='postgres',POSTGRES_PASSWORD=db)
env('cw-redis',REDIS_PASSWORD=secret('chat-redis'))
env('cw-rails cw-sidekiq',ACTIVE_STORAGE_SERVICE='local',ENABLE_ACCOUNT_SIGNUP='false',
    ENABLE_PUSH_RELAY_SERVER='false',FORCE_SSL='false',FRONTEND_URL='http://localhost:13001',
    INSTALLATION_ENV='docker',LOG_LEVEL='info',MAILER_SENDER_EMAIL='Chatwoot <noreply@example.test>',
    NODE_ENV='production',RAILS_ENV='production',RAILS_LOG_TO_STDOUT='true',
    POSTGRES_DATABASE='chatwoot',POSTGRES_HOST='postgres',POSTGRES_PASSWORD=db,
    POSTGRES_PORT=5432,POSTGRES_USERNAME='postgres',REDIS_PASSWORD=secret('chat-redis'),
    REDIS_URL='redis://redis:6379',SECRET_KEY_BASE=secret('chat-key'),
    SMTP_ADDRESS='mailpit',SMTP_DOMAIN='example.test',SMTP_PORT=1025,SMTP_ENABLE_STARTTLS_AUTO='false')
db=secret('tw-db-key')
env('tw-db',POSTGRES_USER='postgres',POSTGRES_PASSWORD=db,POSTGRES_DB='default')
for name,worker in [('tw-server','false'),('tw-worker','true')]:
    env(name,APP_SECRET=secret('tw-app'),ENCRYPTION_KEY=keep('tw-encryption',secrets.token_urlsafe(32)),
        ANALYTICS_ENABLED='false',TELEMETRY_ENABLED='false',SERVER_URL='http://localhost:13000',
        PG_DATABASE_URL=f'postgres://postgres:{db}@db:5432/default',REDIS_URL='redis://redis:6379',
        NODE_PORT=3000,STORAGE_TYPE='local',EMAIL_DRIVER='smtp',EMAIL_FROM_ADDRESS='crm@example.test',
        EMAIL_FROM_NAME='Arivien',EMAIL_SMTP_HOST='mailpit',EMAIL_SMTP_PORT=1025,EMAIL_SMTP_NO_TLS='true',
        LOGIC_FUNCTION_TYPE='LOCAL',CODE_INTERPRETER_TYPE='DISABLED',DISABLE_DB_MIGRATIONS=worker,
        DISABLE_CRON_JOBS_REGISTRATION=worker)
