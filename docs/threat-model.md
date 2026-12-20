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
  Passive inventory reads the cache. [Enhanced discovery](device-inventory.md)
  separately gates multicast, configured neighbor checks and selected
  monitoring. The worker checks the connected subnet before active collection.
- **Rebinding and redirects.** Reject mixed or non-public A answers. Send
  HEAD to the validated literal IPv4 on port 443 with the approved Host and
  TLS server name. Disable environment proxies and redirects. No request
  endpoint accepts a probe destination. Ping receives an argument array.
  LAN checks use the gateway, configured local addresses or selected devices.
  Device edits cannot specify a probe destination. mDNS hints are untrusted.
- **Disclosure.** Live mode exposes the approved names and source IP to the
  resolver, and synthetic traffic to the chosen HTTPS providers. The cloud
  investigator is opt-in and uses [minimized evidence](investigations.md#privacy-and-limits).
  Device IDs can be correlated across calls. Logs
  for unexpected collector failures include only job and exception class.
  Keep the configuration free of secrets. Use a private account and restrict
  data directory access. SQLite is unencrypted. Evidence snapshots can
  include IPs, MACs and labels after individual raw observations expire.
  [Retention](incidents.md#history-and-retention) excludes backups.
- **Local inference.** A [LAN Ollama server](ollama.md) receives minimized
  evidence only after it reports cloud disabled. The worker binds to the
  approved interface address and uses a fixed port and two fixed paths.
  Plain HTTP provides no server authentication or confidentiality. A host
  impersonating the laptop can lie about cloud status, observe evidence
  or fabricate results. Use a trusted network, stable laptop address and
  source-restricted firewall. Treat model decisions as untrusted.
- **Browser and local access.** The API stays on loopback with host checks.
  Dashboard reads require an owner session even on loopback. UI text uses React escaping.
  Use SSH or the [optional HTTPS proxy](lan-access.md). The proxy restricts
  direct peer addresses to one private subnet and verifies the Guardian
  session before forwarding protected requests. Trust the Pi's private CA only for the intended host. Protect
  its keys and never publish the dashboard to the internet. A forwarding
  service on the LAN could conceal a client's real source.
- **Device reports.** Reading a comparison uses local data. A manual review
  saves evidence under incident retention, including local addresses.
  The investigator receives minimized records and can only submit findings
  for that snapshot. Peer replies and timing can still reveal patterns.
- **Manual actions.** The HTTPS proxy limits POST and PATCH to approved paths
  and the configured origin. It strips authorization headers. The API requires
  an [owner session](administration.md) and dashboard header for browser edits.
  Legacy tokens still authorize device, service and investigation actions on loopback.
  The shared account cannot identify individual users. Keep request header logging off.
  Protect backups as credentials. Restoring one can restore an old password
  verifier and an enrollment code digest until its original expiry.
- **Service destinations.** Authenticated operators may authorize additional
  public hostnames for [service monitoring](services.md). The worker binds
  the configured source address, rejects mixed or private answers, pins the
  selected address and uses fixed HTTPS methods and paths. Feed titles are
  untrusted display text. Protect backups containing these authorizations.
  HTTPS management also permits service creation, replacement and removal
  through the specific proxy routes.
- **Resource and availability risk.** Bounded concurrency, timeouts, retries,
  query limits and a single scheduler limit load. Watch disk usage as the database and
  backups grow. Household traffic never depends on Guardian.

The dispatcher limits actions, validates references and keeps model text
out of commands. A valid citation does not prove a conclusion. Treat findings
as untrusted. The dashboard renders them as plain text. Keep worker credentials
and API management tokens separate and protect local Docker access.

## Release trust boundary

The root-owned updater controls Docker. Keep it and the systemd units outside
the application image and the writable data directory. Only install reviewed
host files. No container mounts the Docker socket. The Pi trusts GitHub OIDC,
Sigstore, the named repository's protected main workflow and its maintainers.
An authorized malicious release can access local data. Signatures authenticate
the publisher and digest, without guaranteeing the code is harmless. Protect
workflow changes and administrator credentials. Keep public transparency log
disclosure and optional ntfy traffic in mind before activation.

During [adoption](signed-releases.md), the updater selects the running
Compose project and checks its mounts and volume users before stopping
it. The signed importer has read-only access to the old volume, no network
and write access to the empty managed data directory. Both copies and any
failed import contain private history. Do not run another deployment or
alter the source volume during the move.

The updater suppresses subprocess diagnostics that can contain environment
file values. Its alerts include release information or an error class.
The packaged API disables request access logs, and invalid configuration
errors omit YAML values. Keep debug logging off and credentials out of URLs.
Backups include private history and queued jobs. Restrict access to the
database and manifest together. A checksum cannot authenticate an untrusted
backup. See [managed backups](updates.md#managed-backups).

The updater pins the verified digest and rejects older workflow runs once
enrolled. Its state and snapshots are sensitive local files. A compromised
host or lost state defeats those controls. See [recovery](updates.md).
