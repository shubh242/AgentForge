# Payments asynchronous processing

## Webhook delivery failure

Use this runbook for `webhook_delivery_failed`. Confirm the endpoint status,
signature validation, retry count, and event ID. Retry through the durable
delivery queue using the same event ID; do not manufacture a new event.
Contact the consuming service owner when failures are isolated to one endpoint.

## Settlement reconciliation mismatch

Use this runbook for `settlement_mismatch`. Compare gateway settlement records,
internal ledger entries, currency conversion, fees, and cutoff time. Freeze
automatic adjustment for an unexplained mismatch, create a reconciliation case,
and escalate to finance/payments operations with the affected settlement IDs.

## Fraud screening unavailable

Use this runbook for `fraud_check_unavailable`. Check the fraud provider status
and the configured fail-open or fail-closed policy. Do not change that policy
during an incident without the approved risk owner. Queue or decline payments
according to the configured policy and monitor approval impact.

## Response serialization failure

Use this runbook for `response_serialization_error`. The payment may have been
processed even though the client did not receive a valid response. Look up the
payment by correlation ID and idempotency key before retrying. Inspect the API
response schema change and serialization logs, then return the established
payment outcome where possible.
