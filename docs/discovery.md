# Discovery notes

**This is a synthetic scenario.** There is no real customer. The tenants, users and needs below were invented to give the project a realistic shape. No interviews took place.

## Who the users are

| User | Tenant role | What they do |
|---|---|---|
| Account staff at a client | `member` | Store notes. Ask questions. Request summaries. |
| Read-only staff at a client | `viewer` | Read notes and use the AI routes. Cannot change anything. |
| Client administrator | `admin` | Everything a member does, plus delete documents and view the client's own cost. |
| Finance analyst at the service owner | none (uses the CLI) | Runs the monthly cost table for all tenants. |
| Security reviewer at the service owner | none | Reads the threat table, tests, logs and runbook. |
| On-call engineer at the service owner | none | Responds to alerts with the runbook. |

The two invented tenants are `tenant_alder` and `tenant_birch`.

## What finance needs

- Cost per tenant per month, split by model.
- Input and output tokens shown separately, because they are priced separately.
- A clear mark when token counts are estimates.
- Prices they control. The file `config/prices.json` holds placeholder values that finance must replace.
- A record for every billable request, including failed ones that still used tokens.

## What security needs

- Proof that one tenant cannot reach another tenant's data. Tests, not statements.
- Identity on every request, with roles.
- Sensitive values kept away from the model vendor.
- A defense against instructions hidden in stored documents, with honest limits.
- A way to rotate the signing key.
- A written procedure for a suspected cross-tenant leak.

## Success metrics

These are targets for the project. The right column says what was measured here.

| Metric | Target | Status in this repository |
|---|---|---|
| Cross-tenant reads in the security tests | Zero | Met. All isolation tests pass. |
| Raw sensitive patterns reaching the model interface in tests | Zero | Met for the patterns covered. See limitations. |
| Authenticated requests with a usage row | All | Met in tests and in the load runs. If the database is down, the row goes to the log. |
| Error rate under modest load with the stub model | Below the alert threshold in `alerts/rules.json` | Met in the load runs (`benchmarks.md`). |
| p95 latency under modest load with the stub model | Below the alert threshold in `alerts/rules.json` | Met in the load runs (`benchmarks.md`). |
| Answer quality with a real model | To be defined | Not yet run. No model key was available. |
| Monthly cost accuracy against a vendor invoice | To be defined | Not yet run. No real usage or invoice exists. |

## Assumptions

- Two tenants at first, with a small number of users each. No scale figure was given, so none is claimed.
- Tenants accept a shared database if isolation is enforced and tested. A tenant that demands a dedicated database changes the design (see `decisions.md`).
- An SSO provider will issue tokens in production. Local token minting is a stand-in.
- Notes are short text. No files, images or very long documents.
- English text. The masking and injection patterns were written for English and for a few number formats.
- Users in a tenant may see all of that tenant's notes. There is no per-document permission.
- The model vendor should not receive emails, phone numbers, card numbers or government ids.
- Finance works in calendar months in UTC.

## Open questions for a real engagement

- Which identity provider, and which claim carries the tenant?
- Is there a regulatory regime that sets data residency or retention rules?
- Does any tenant require a dedicated database or its own encryption key?
- What is the expected request volume and the latency the users will accept?
- Who reviews flagged documents, and how fast?
