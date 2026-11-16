# Security scope

AegisRM is a local synthetic-data prototype, not a production banking service. It has not undergone an independent security, privacy or regulatory assessment.

## Intended use

- Bind the development service to loopback and use fictional records only.
- Keep provider execution disabled. Real-looking provider keys do not enable live operation.
- Treat local bearer tokens as development identities, not enterprise authentication.
- Use preview auto-connect only for an isolated local demonstration. It intentionally exposes temporary customer/RM/operator identities to clients that can reach the preview.
- Keep credentials, databases, recordings and logs out of version control. The application does not provide encrypted storage or a production retention/deletion program.

Hash-linked events do not protect against an attacker who controls and rewrites the database. Illustrative rule matching is not comprehensive sensitive-data detection or multilingual safety enforcement.

## Reporting an issue

Do not open a public issue containing tokens, customer information, recordings, private logs or exploitation details. Use GitHub's private vulnerability reporting option if available, or contact the repository owner through their GitHub profile to arrange a private report. Public issues should contain only a minimal synthetic reproduction with sensitive details removed.

Please include the affected revision, expected versus observed behavior, and a synthetic reproduction. No response time, bug bounty or production support commitment is offered.
