# FastAPI Webhook Receiver — HMAC, Idempotência e Retentativas

Serviço REST em **Python + FastAPI + SQLAlchemy 2.0** para recepção confiável de webhooks com:
- **Validação de assinatura HMAC-SHA256** (`X-Webhook-Signature` + `X-Webhook-Timestamp`) com comparação em tempo constante e janela anti-replay;
- **Idempotência por `event_id`** (via cabeçalho `X-Event-Id` ou campo `event_id` no JSON), evitando reprocessamento de entregas duplicadas;
- **Fila de retentativas com backoff exponencial** e encaminhamento automático para `dead_letter` após esgotar `max_attempts`, com histórico detalhado em `webhook_delivery_attempts` e endpoint para reenfileirar (`requeue`);
- **Persistência SQL compatível com [`sql-webhook-analytics`](https://github.com/EaRodriguesH/sql-webhook-analytics)**: usa o mesmo esquema (`webhook_events` e `webhook_delivery_attempts`) em SQLite por padrão ou PostgreSQL via `DATABASE_URL`, permitindo rodar diretamente as views e relatórios SQL do projeto irmão sobre o mesmo banco.

## Rotas principais

- `GET /health` — verificação básica do serviço;
- `POST /webhooks/{source}` — valida assinatura HMAC/timestamp, registra o evento de forma idempotente e processa;
- `GET /webhooks/events` — lista eventos (filtros opcionais `status`, `source`, `limit`);
- `GET /webhooks/events/{event_id}` — detalhe do evento e histórico de tentativas;
- `POST /webhooks/events/{event_id}/requeue` — reenfileira um evento em falha/dead-letter preservando o histórico anterior;
- `POST /webhooks/retries/run` — processa eventos com `retry_scheduled` vencidos;
- `GET /webhooks/stats` — contagem de eventos por status.

## Como rodar

Pré-requisito: **Python 3.11+**.

```bash
python -m venv .venv
# Windows (PowerShell)
.\.venv\Scripts\Activate.ps1
# Linux / macOS
# source .venv/bin/activate

pip install -e ".[dev]"
pytest -v
```

Para subir localmente (a variável `WEBHOOK_SECRET` é obrigatória):

```bash
# Windows (PowerShell)
$env:WEBHOOK_SECRET = "seu-segredo-local"
uvicorn webhook_receiver.app:create_app --factory --reload --port 8000

# Linux / macOS
# WEBHOOK_SECRET="seu-segredo-local" uvicorn webhook_receiver.app:create_app --factory --reload --port 8000
```

### Exemplo de envio assinado

A assinatura é `sha256=HMAC_SHA256(WEBHOOK_SECRET, "{timestamp}.{raw_body}")`:

```bash
TS=$(date +%s)
BODY='{"event_id":"evt-001","event_type":"order.paid","data":{"order_id":"ord-1"}}'
SIG="sha256=$(printf '%s.%s' "$TS" "$BODY" | openssl dgst -sha256 -hmac "$WEBHOOK_SECRET" -r | cut -d' ' -f1)"

curl -X POST http://localhost:8000/webhooks/store \
  -H "Content-Type: application/json" \
  -H "X-Webhook-Timestamp: $TS" \
  -H "X-Webhook-Signature: $SIG" \
  -d "$BODY"
```

## Decisões técnicas e limitações assumidas

- **Processamento síncrono + fila de retentativas no banco**: simplifica a arquitetura para cargas moderadas sem depender de Redis/Celery. Em produção de alto volume, o acionamento de `run_due_retries` deve rodar em worker/cron dedicado.
- **SQLite como padrão local**: permite rodar e testar sem infraestrutura externa; para PostgreSQL, basta apontar `DATABASE_URL` e instalar o driver (`psycopg`).
- **Limitações assumidas**: endpoints operacionais (`/webhooks/events`, `/requeue`, `/retries/run`) não implementam autenticação administrativa própria neste exemplo de portfólio.

## Nota de autoria

Projeto de portfólio desenvolvido com apoio de IA e revisado pelo Eric.

## Licença

MIT — ver [LICENSE](LICENSE).
