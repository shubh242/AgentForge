# Payment declines and validation

## Issuer declines and insufficient funds

Use this runbook for `card_declined` and `insufficient_funds`. These are
normally customer/payment-method outcomes, not service outages. Confirm the
issuer code, present a safe customer message, and allow a new payment method.
Do not automatically retry an issuer-declined request. Escalate only if decline
rate is abnormally high across issuers, currencies, or regions.

## Expired cards and invalid currency or amount

Use this runbook for `card_expired`, `currency_not_supported`, and
`amount_limit_exceeded`. Validate request fields against the public API
contract, supported currency configuration, and processor limits. Return a
clear validation response and do not create a gateway attempt for invalid
input. If a recently supported currency begins failing, inspect the relevant
configuration change and provider account settings.
