# Payments gateway failures

## Gateway 5xx responses

Use this runbook when `gateway_5xx` errors or a `GatewayServerError` alert is
firing. Confirm the error rate and impacted gateway operation from live logs.
Avoid retrying non-idempotent payment requests until an idempotency key is
confirmed. Check provider status and recent configuration or deployment changes.
If errors exceed the incident threshold, page the payments on-call and the
gateway vendor. Recover by failing over only when the provider contract permits
it, then verify successful authorization and capture events.

## Gateway timeout or connection reset

Use this runbook for `gateway_timeout` or `gateway_connection_reset`. Verify
DNS, TLS handshake, connect timeout, and upstream latency separately. Preserve
the payment correlation ID before any retry. Use exponential backoff and the
configured retry-after value; do not create a second charge until the first
attempt's final state is known. Escalate persistent transport failures to the
gateway provider with timestamps and request IDs.

## TLS and protocol errors

Use this runbook for `gateway_tls_error` or `gateway_invalid_response`.
Validate certificate expiry, trusted CA chain, hostname, cipher compatibility,
and the configured provider endpoint. For invalid responses, capture the safe
response metadata, protocol version, and content type; do not log PAN or other
payment data. Roll back a recent endpoint, certificate, or client-library
change only when the live evidence ties it to the error onset.
