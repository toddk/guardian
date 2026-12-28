# Ask Guardian

Open **Settings → Investigations** and select [Ollama](ollama.md) or
**Local simulation**. The simulator returns a labeled measurement
summary without contacting a model. Automatic investigations and
diagnostic probes can stay off. If the selected provider is disabled
or OpenAI, chat remains unavailable.

Open **Ask Guardian** beside Network overview. Choose 24 hours, 7 days
or 30 days, then ask a short question. Try “How reliable was DNS?”
and follow up with “How did that compare with HTTPS?” Open **Review
citations and evidence** to check the measurements behind an answer.
Use **Health history** to explore individual periods.

## What the assistant knows

Each question captures a fixed summary of the selected
[history window](incidents.md#health-history). It includes attempt counts,
failures, skips, coverage, response times, the periods with most failures
and highest mean latency, and retained warning counts by type. Periods
in model evidence use UTC. The assistant cannot look up arbitrary times,
inspect traffic, change settings or run probes. A reference confirms that
a measurement exists. Review the interpretation before acting on it.

The existing worker handles one investigation at a time. An unavailable
laptop can delay an answer. Ollama receives your question as typed,
the current measurement summary and up to two previous completed
questions and answer summaries in this thread. Guardian checks the
laptop's local-only mode and never switches chat to a cloud provider.
Leave credentials and sensitive details out of questions. A change
of provider, model or laptop starts a separate conversation.

## Storage and deletion

The browser tab remembers a random thread identifier across reloads.
The dashboard shows the latest 12 turns. Closing the dialog leaves a
pending job running. Guardian stores questions, evidence and answers
in its local investigation database under the incident retention policy.
Questions are excluded from the incident feed and warning counts.

Use **Clear conversation** after outstanding work finishes to delete
the thread, including older turns and run audits, from the active database.
Closing the tab can lose access to its identifier. Existing backups and
any independent laptop records have their own retention.

## Upgrade an existing Pi

Health history uses the existing hourly data. No database migration
or YAML edit is needed for these features.

1. Follow [managed backups](updates.md#managed-backups) to refresh
   the host updater from a reviewed checkout containing these changes.
   The signed application image cannot replace the host script. The
   next completed timer check starts [update history](updates.md#dashboard-update-history).
2. After the new application is running, follow the
   [LAN HTTPS instructions](lan-access.md#2-enable-https-on-the-pi)
   to refresh the proxy from that same checkout. Use the existing wired
   IP, prefix and port. For an installation at 192.168.1.73/24 on port
   9443, the command from the repository root is
   `sudo python3 deploy/lan/setup.py 192.168.1.73/24 --port 9443`.
   The proxy now permits the signed-in dashboard to submit and clear
   questions. An older proxy can still show the dialog but reject writes.
3. Verify a completed check under **Settings → System** and ask a
   question about a period with measurements. Confirm the evidence
   agrees with the health dashboard.
