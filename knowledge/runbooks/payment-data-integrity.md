# Payments data integrity

## Duplicate capture and idempotency conflict

Use this runbook for `duplicate_capture_detected` or `idempotency_key_conflict`.
First determine whether a charge was actually captured; never issue a blind
refund or retry. Compare idempotency key, request payload fingerprint, payment
ID, provider reference, and ledger state. An idempotency key reused with a
different payload is a client bug and must return a conflict. A duplicate
capture requires a payment reconciliation review and potential refund under the
payments refund procedure.

## Ledger persistence and database contention

Use this runbook for `ledger_write_failed` or `database_lock_timeout`. Preserve
the provider result and correlation ID before retrying persistence. Inspect
database saturation, lock wait time, slow queries, and transaction boundaries.
For a known provider success but failed ledger write, queue reconciliation;
never resubmit the payment request. Page database on-call for sustained lock
timeouts or capacity exhaustion.
