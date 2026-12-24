# Run investigations on a laptop with Ollama

Guardian runs the monitoring and investigation loop on the Pi. The laptop
receives [minimized evidence](investigations.md#privacy-and-limits) and
returns one structured decision at a time. The Pi validates each tool
request, checks citations and records the outcome. No packet capture,
raw IP inventory, browsing history or OpenAI credentials go into the prompt.
Ollama jobs have no cloud fallback. Normal monitoring still uses your
configured external targets, DNS resolver and service feeds.

## Prepare the laptop

1. Install [Ollama](https://ollama.com/download) and start it locally.
   Start with [qwen3:8b](https://ollama.com/library/qwen3:8b). Try
   [qwen3:4b](https://ollama.com/library/qwen3:4b) if the larger model
   exceeds the Pi's 60-second investigation budget. Downloading weights
   requires internet access. Run these commands on the laptop.

   ```sh
   ollama pull qwen3:8b
   ollama list
   ```

2. Choose a stable IPv4 address on the subnet already authorized in Guardian.
   Restrict inbound TCP 11434 to the Pi's address before enabling LAN access.
   Use a trusted private network. The [Ollama API](https://docs.ollama.com/api/authentication)
   uses plain HTTP here and has no local password. A device with access could
   use the server. Never forward this port to the internet. Guardian's
   dashboard HTTPS certificate does not protect the separate model connection.

3. On macOS, quit the Ollama app after pulling the model so it does not
   keep the server running. In a terminal, substitute the **laptop's** actual
   LAN address for the example below. Leave the terminal running.

   ```sh
   OLLAMA_NO_CLOUD=1 OLLAMA_HOST=192.168.1.50:11434 ollama serve
   ```

   This binds the server to that one address for the current process.
   See [Ollama's networking and local-only settings](https://docs.ollama.com/faq).
   Stop it with Ctrl+C before restarting the desktop app.

4. From the Pi, verify the authorized laptop address without sending evidence.

   ```sh
   curl --noproxy '*' --max-time 3 -fsS http://192.168.1.50:11434/api/status
   ```

   Expect `"cloud":{"disabled":true}` with possible additional fields.
   If the endpoint returns 404, update Ollama. Guardian checks this
   [server status](https://github.com/ollama/ollama/blob/main/server/routes.go)
   before every prompt. A missing or ambiguous confirmation blocks inference.
   This check depends on the server telling the truth.

## Configure Guardian

In a live deployment, sign in and open **Settings → Investigations**.

1. Select **Ollama · Local network**. Enter the laptop's IPv4 address alone
   and the exact installed model tag. Guardian uses TCP 11434 and rejects
   URLs, off-subnet addresses, the gateway and cloud tags. The worker
   also rejects its own source address. Fixture mode stays offline.
2. For the first trial, clear **Queue investigations automatically** and
   leave diagnostic probes off. Confirm permission to send evidence to the
   laptop, enter the administrator password and save. No Pi YAML changes,
   OpenAI key or proxy refresh are needed for this feature.
3. Open an incident and choose **Investigate**, or request a device review.
   Expand the job to check its provider, model, tool history and evidence.
   Saving settings alone sends no test prompt. Enable automatic investigations
   when you are satisfied with the results.

The worker uses [structured output](https://docs.ollama.com/capabilities/structured-outputs)
with a bounded context, response size and time budget. If the laptop sleeps,
monitoring continues. Connection failures can retry after 30 and 120 seconds.
After the last failed attempt, wake the laptop and request a fresh investigation.
A missing model or a failed local-only check needs correction before retrying.
An invalid response or unsupported citation cannot become an accepted report.

If a run shows `invalid_arguments`, Ollama answered but supplied fields
that did not match the requested tool. Expand the attempt and its run
details to see the denied tool. Guardian omits rejected argument values
from the audit. Start a new investigation to retry a failed job.

Guardian limits each Ollama decision to the argument combinations for
the available tools. Device and service lookups use identifiers already
seen in the evidence or earlier results. Device reviews and the last
decision of an investigation allow only a findings report. The worker
checks every response separately before executing a tool.

Changing the local destination cancels pending Ollama work. A request already
sent may finish. The worker rechecks provider permissions between decisions.
Changing providers never transfers an existing local job to a cloud provider.
OpenAI remains a separate, explicit setting.
