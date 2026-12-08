# Hermes · Assinaturas em sandbox

Checkout de cursos fictícios com planos mensal, semestral e anual. O Hermes libera a biblioteca quando o servidor confirma o pagamento. Se o aluno fechar o navegador, o webhook do Stripe ainda pode concluir a compra. Se a notificação chegar duas vezes ou fora de ordem, a assinatura conserva a vigência do período efetivamente pago.

**Tecnologias** · Python 3.13, FastAPI, SQLite, SDK oficial do Stripe e pytest. O FastAPI serve a interface em HTML, CSS e JavaScript.

## Execute e experimente

Na pasta `hermes-assinaturas`, com o [uv](https://docs.astral.sh/uv/getting-started/installation/) instalado, execute:

```sh
uv sync --locked
uv run --locked uvicorn hermes.main:create_app --factory --host 127.0.0.1 --port 8011
```

1. Abra o [checkout local](http://127.0.0.1:8011). Entre em **Minha biblioteca** para ver o acesso bloqueado. Volte para **Planos**.
2. Escolha um plano, clique em **Simular pagamento** e feche a aba assim que aparecer **Pedido enviado**.
3. Reabra o mesmo endereço no mesmo perfil do navegador. Após a confirmação, **Minha biblioteca** mostra a vigência e as três aulas. Uma janela privativa permite experimentar outro plano.

O modo local funciona sem conta Stripe ou arquivo `.env`. O cartão é fictício e automático nos dois modos. A página pede apenas a escolha do plano.

| Plano | Período | Valor fictício por ciclo |
| --- | --- | ---: |
| Mensal | 1 mês | R$ 39,00 |
| Semestral | 6 meses | R$ 198,00 |
| Anual | 12 meses | R$ 348,00 |

## Como o backend confirma o acesso

O checkout reserva o pedido no SQLite e envia seu identificador nos metadados da assinatura. O HTTP 202 indica que o pedido foi recebido. A liberação depende da confirmação no servidor.

| Situação | O que o Hermes faz |
| --- | --- |
| O aluno fecha o navegador | O webhook localiza o pedido pelo identificador, inclusive quando o evento chega antes da resposta de criação da assinatura. |
| O banco gravou, mas o Stripe não recebeu a resposta | O ID do evento é chave primária. Seu registro e a atualização do acesso compartilham uma transação. Um reenvio recebe sucesso após o commit anterior. Uma falha antes do commit permite nova tentativa. |
| Eventos diferentes descrevem o mesmo pagamento ou chegam fora de ordem | O backend consulta a assinatura e a última fatura no Stripe. Confere produto, preço e período do item pago e grava a data de vencimento desse período. |
| Duas consultas terminam em ordem inversa | Cada gravação confere a revisão local lida antes da chamada de rede. Em caso de conflito, a transação é revertida e o endpoint devolve HTTP 503 para nova tentativa. |

A rota da biblioteca verifica a sessão e o vencimento a cada consulta. Uma renovação em atraso preserva o tempo já pago. O cancelamento imediato bloqueia o acesso quando o servidor processa o evento.

## Testes e leitura do código

```sh
uv run --locked pytest -q
uv run --locked ruff check .
uv run --locked ruff format --check .
```

Os testes usam arquivos SQLite temporários. Nos testes do SDK, o transporte HTTP retorna respostas simuladas. O workflow do GitHub Actions está configurado para executar a suíte e o Ruff em pushes e pull requests.

| Para avaliar | Comece por |
| --- | --- |
| Idempotência, transações e concorrência | [Processamento do pedido](hermes/billing.py) e [restrições do banco](hermes/db.py) |
| Reenvio após resposta perdida, rollback e eventos fora de ordem | [Testes de webhooks](tests/test_webhooks.py) |
| Consulta da fatura e cálculo da vigência | [Provedores de pagamento](hermes/providers.py) e [testes do SDK](tests/test_stripe_provider.py) |
| Assinatura do webhook e proteção da biblioteca | [Rotas HTTP](hermes/main.py) e [testes de checkout](tests/test_checkout.py) |

## Configuração do Stripe em sandbox

Para experimentar a entrega de eventos pelo Stripe, crie um produto em uma sandbox e autentique a [Stripe CLI](https://docs.stripe.com/stripe-cli) na mesma conta de teste. O Hermes define o preço e a recorrência do plano ao criar a assinatura.

**1. Encaminhe os eventos para o servidor local.** Deixe este comando em execução em um terminal:

```sh
stripe login
stripe listen --events invoice.paid,invoice.payment_failed,invoice.voided,customer.subscription.created,customer.subscription.updated,customer.subscription.deleted,customer.subscription.paused,customer.subscription.resumed --forward-to http://127.0.0.1:8011/webhooks/stripe
```

**2. Configure as variáveis de ambiente.** Copie [`.env.example`](.env.example) para `.env`. O Git ignora o arquivo local.

| Variável | Valor ou finalidade |
| --- | --- |
| `BILLING_MODE` | `local` por padrão. Use `stripe` para o teste com o provedor. |
| `STRIPE_SECRET_KEY` | Chave `sk_test_...` da sandbox. |
| `STRIPE_PRODUCT_ID` | ID `prod_...` do produto fictício criado na sandbox. |
| `STRIPE_WEBHOOK_SECRET` | Segredo `whsec_...` exibido por `stripe listen`, usado para validar a assinatura do corpo da requisição. |
| `HERMES_DATA_DIR` | Opcional. Diretório dos bancos SQLite. O padrão é `data/`, com arquivos separados para os modos local e Stripe. |

**3. Inicie o servidor com a configuração.** Caso o simulador local esteja rodando na porta 8011, encerre-o com Ctrl+C antes de executar:

```sh
uv run --locked --env-file .env uvicorn hermes.main:create_app --factory --host 127.0.0.1 --port 8011
```

Confira **Sandbox do Stripe** no checkout e simule uma compra. O servidor usa o método de teste `pm_card_visa`. Acompanhe a fatura no painel do Stripe e a entrega no terminal da CLI. Para testar a revogação, cancele a assinatura imediatamente na sandbox e reabra a biblioteca.

O SDK usa a versão de API `2025-08-27.basil`. Para testar reentregas automáticas a um destino registrado, configure um endpoint HTTPS de desenvolvimento para eventos *snapshot* nessa versão e use o segredo do próprio destino. [Comportamento de entrega do Stripe](https://docs.stripe.com/webhooks#automatic-retries)

## Limitações conhecidas

- **O simulador local cobre um ciclo.** Ele persiste confirmações pendentes e retoma a entrega após reiniciar. As cobranças recorrentes dependem do modo Stripe.
- **A identidade depende do cookie da demonstração.** Apagar o cookie ou trocar de perfil perde o vínculo com a compra. O SQLite atende à execução em uma única máquina.
- **Uma criação com resultado incerto exige reconciliação após 23 horas.** Até esse limite, **Retomar pagamento** reutiliza o pedido e suas chaves. Depois disso, consulte o `order_id` na sandbox e reenvie o evento se a assinatura existir. O limite evita criar uma segunda assinatura após a expiração da chave. [Idempotência no Stripe](https://docs.stripe.com/api/idempotent_requests)
