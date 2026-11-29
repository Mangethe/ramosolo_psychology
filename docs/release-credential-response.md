# Protected database credential response

The historical finding concerns a **PostgreSQL login password used by a database connectivity/test integration**. The affected database and principal, any reuse, and current validity are unconfirmed. Track the work in the practice’s restricted incident record. Keep the password, connection string, account identifiers and provider evidence in the authorised secret store or incident system.

1. The authorised database and integration owners confirm the source system and affected principal using protected inventory and provider records. Identify active consumers, owner or administrative rights, and any shared use. Review access and authentication logs for the relevant exposure window. Preserve redacted evidence and follow the practice’s incident assessment process.
2. If the principal is already retired, use provider-side evidence to confirm it cannot authenticate, has no active sessions and has no remaining consumers. Review credential reuse separately. If the principal is active, approve a maintenance window and rollback plan, then prepare a separate least-privilege replacement identity. Inventory each web, worker, maintenance, CI and backup consumer before changing it.
3. The authorised operator provisions and distributes the replacement via the protected secret store, verifies each intended consumer over TLS, and switches connections in the approved order. Revoke or retire the exposed access and terminate remaining sessions after the cutover. A rollback uses another approved replacement identity. Keep the exposed credential retired.
4. Confirm the old access and sessions are disabled through the provider and confirm new connections, job processing, backup access and least privilege. Record completion, scope and evidence, including any outstanding reuse remediation. Removing current files or history references does not revoke a database credential.

Release preparation does not perform or verify a live rotation.
