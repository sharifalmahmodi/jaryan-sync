# Security

- Site tokens are stored only as SHA-256 hashes; the plaintext is shown once.
- The console and metrics require an admin token. Prefer the
  `Authorization: Bearer` header over the `?token=` fallback (field laptops).
- Run the hub behind TLS (reverse proxy) when it leaves a trusted LAN;
  record payloads are not encrypted by Jaryan itself in v0.1.
- Report vulnerabilities privately via GitHub security advisories on this
  repository. Do not open public issues with exploit details.
