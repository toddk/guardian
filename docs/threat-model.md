# Threat model

Protect local inventory, availability of household connectivity and the
operator's authorization boundary. Assume untrusted device data, DNS responses
and HTTP servers. Trust the operator, local account, configuration, installed
dependencies, host routing and operating system.

- **Unauthorized probing.** Live mode requires one named Linux interface,
  a private IPv4 /24 through /30, an in-scope gateway, an explicit public IPv4
  resolver and two to four distinct hostnames. Choose independent operators.
  The source address is checked on each job. DNS and HTTPS bind that address.
  The kernel chooses routes, so check policy routing on multi-homed hosts.
  Discovery requires a second opt-in and sends no packets.
- **Rebinding and redirects.** Reject mixed or non-public A answers. Send
  HEAD to the validated literal IPv4 on port 443 with the approved Host and
  TLS server name. Disable environment proxies and redirects. No request
  endpoint accepts a probe destination. Ping receives an argument array.
  The only LAN target is the authorized gateway.
- **Disclosure.** Live mode exposes the approved names and source IP to the
  resolver, and synthetic traffic to the chosen HTTPS providers. No inventory,
  credentials, browsing data or packets go to a model. No model runs. Logs
  for unexpected collector failures include only job and exception class.
  Keep the configuration free of secrets. Use a private account and restrict
  data directory access. SQLite is unencrypted. Evidence snapshots can
  include IPs, MACs and labels after individual raw observations expire.
  [Retention](incidents.md#history-and-retention) excludes backups.
- **Browser and local access.** Keep loopback publishing, host checks,
  read-only routes and same-origin access. UI text uses React escaping. Local
  users and processes with host access may read data. Host validation alone
  provides no authentication. Use SSH for remote access. LAN access must
  wait for authenticated TLS, authorization, mutation auditing and CSRF
  protection. Never publish the dashboard to the internet.
- **Resource and availability risk.** Bounded concurrency, timeouts, retries,
  query limits and a single scheduler limit load. Watch disk usage as the database and
  backups grow. Household traffic never depends on Guardian.

Future tools must enforce scope and budgets outside the model. Treat all
tool output and model responses as untrusted. Require explicit cloud opt-in,
minimize evidence, pseudonymize identities and validate referenced records.

## Release trust boundary

The root-owned updater controls Docker. Keep it and the systemd units outside
the application image and the writable data directory. Only install reviewed
host files. No container mounts the Docker socket. The Pi trusts GitHub OIDC,
Sigstore, the named repository's protected main workflow and its maintainers.
An authorized malicious release can access local data. Signatures authenticate
the publisher and digest, without guaranteeing the code is harmless. Protect
workflow changes and administrator credentials. Keep public transparency log
disclosure and optional ntfy traffic in mind before activation.

The updater pins the verified digest and rejects older workflow runs once
enrolled. Its state and snapshots are sensitive local files. A compromised
host or lost state defeats those controls. See [recovery](updates.md).
