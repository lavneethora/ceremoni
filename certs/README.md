# certs

`supabase-ca.crt` is Supabase's root certificate authority, downloaded from
Project Settings, Database, SSL Configuration. Supabase's pooler presents a
certificate signed by it, and it is in no system trust store, so verifying
that certificate needs this file.

It is a public trust anchor: a public key and a signature, no private key,
nothing that authenticates us. `openssl x509 -purpose` reports it as an SSL
server CA, not an SSL client certificate. That is why it is committed rather
than ignored, and it is also what a deployed instance would need in order to
verify its own database connection.

Nothing else belongs in here. A private key or a client certificate is a
credential and must never be committed.

Valid until 26 April 2031.
