# Run Muse Glimmer with Guardian

Guardian can use Meta's [Muse Inference](https://github.com/meta-models/muse-inference)
server as a local investigation provider. This is separate from Ollama: Muse
Inference serves an OpenAI-compatible API on the machine running the model.
Guardian connects to that machine over the authorized LAN and does not send
prompts to a cloud service or fall back to OpenAI.

Muse Glimmer 1.5 requires supported hardware. The upstream project currently
documents macOS 26.2 or newer on Apple silicon, or Linux with a supported
NVIDIA or AMD GPU. Check its setup guide for current platform requirements.
The Guardian Pi itself is not a supported inference target; run the model on a
capable laptop or workstation.

## Start the local server

Install Muse Inference in its own Python environment on the model machine:

```sh
uv venv --python 3.12 .venv
source .venv/bin/activate
uv pip install muse-inference
muse-inference pull glimmer_1_5
muse-inference serve --host 192.168.1.50 --port 8000
```

Replace `192.168.1.50` with the model machine's stable IPv4 address. Muse
Inference documents `glimmer_1_5` as the Glimmer 1.5 API model ID; verify it
with `GET /v1/models`. Restrict inbound TCP port 8000 to the Guardian Pi's
address using the model machine's firewall. Do not expose the API to the
internet or an untrusted network. The server has no API key by default.

## Configure Guardian

In **Settings → Investigations**, select **Muse Inference · Local network**,
enter the model machine's address and model ID, then explicitly authorize
sending minimized evidence to it. Keep automatic investigations disabled
until you have reviewed a few runs. Guardian uses port 8000 and validates
each response and tool request locally; only the fixed model endpoint on the
authorized subnet is contacted.

Muse Glimmer's server supports JSON-object output but does not enforce
Guardian's JSON schema. Guardian asks for JSON, then validates the returned
decision and denies unknown or out-of-scope tools before any action. A malformed
response or invalid evidence citation cannot become an accepted report.
Inference remains subject to Guardian's normal tool, token and time budgets.

This is a local model connection, not an Ollama server. Existing Ollama
settings remain unchanged. If the run reports that the model is missing, check
the exact ID from `GET /v1/models`; if the API is unsupported, update
Muse Inference. If the server is unreachable, check its bind address, the
configured laptop address and the firewall rule.
