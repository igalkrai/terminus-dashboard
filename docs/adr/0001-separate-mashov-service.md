# A separate service reads Mashov

Mashov has no public API. Reading it takes a login, cookies, a token header and a device pass that must be renewed, and repeated failed logins lock the parent's account. A Terminus extension can only fetch plain URLs, so a small standalone service (`mashov/`) logs in and serves today's School Messages as JSON on the internal Docker network, where the family dashboard extension polls it like any other source.

## Considered Options

- **Log in from Terminus itself.** Rejected: it would add a private integration to the core of a fork that still merges from upstream.
- **A scheduled job that writes into the Terminus database.** Rejected: it ties the job to the Terminus schema, and the extension's own refresh writes the same data.

## Consequences

- The password is typed once into `check_login.py` and never stored. The service holds only the device pass, in `~/.mashov` on the server.
- After a rejected login the service stops trying until `check_login.py` runs again.
- The service has no published port. Only Terminus reads it.
