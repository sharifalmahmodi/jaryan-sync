# Security

- Site tokens are stored only as SHA-256 hashes; the plaintext is shown once.
  A site token may only push its own site's operations (0.4.0 identity
  contract); re-registering a site revokes its prior tokens, so a leaked
  site token is rotated by re-registering that site.
- The console and metrics require an admin token. Prefer the
  `Authorization: Bearer` header over the `?token=` fallback (field laptops).
- Run the hub behind TLS (reverse proxy) when it leaves a trusted LAN;
  record payloads are not encrypted by Jaryan itself in v0.1.
- Report vulnerabilities privately via GitHub security advisories on this
  repository. Do not open public issues with exploit details.
