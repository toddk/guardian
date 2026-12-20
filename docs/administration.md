# Administrator setup

Guardian now asks for the administrator password before displaying data.
Existing accounts carry over. The updated proxy uses the same session.
No new password or YAML edit is needed for an enrolled owner. If an
older proxy still prompts for a username, follow the upgrade steps below.

## Upgrade from a managed Pi

1. Pause the update timer and wait for the current update to finish.
   Follow [managed backups](updates.md#managed-backups) to refresh the
   reviewed host files with `sudo deploy/install.sh` and make a backup
   before migration. Keep the current mode and environment. The host
   updater needs to recognize schema 007 for future backups and rollback.
2. Once a signed build containing these changes is available, use the
   [managed updater](updates.md#operate-the-managed-stack). Check the accepted
   run, readiness and expected mode. An image update alone leaves the
   host updater and proxy rules unchanged.
3. For LAN access, repeat the [HTTPS proxy setup](lan-access.md) with the
   authorized IP, subnet and port. Use the trusted HTTPS URL. A stale proxy
   may display Settings but reject sign-in with 403. Alternatively use an
   SSH tunnel to the loopback API. Keep port 8000 private.
4. Verify setup and service editing. Resume the timer if previously enabled.

For native upgrades, back up, stop the API and worker, rebuild the frontend,
run `uv run alembic upgrade head` with the intended configuration, then
restart both processes.

## Create the administrator

Open Guardian and look for **Create administrator**. In a private SSH terminal on the
standard managed Pi, run this once.

```sh
sudo docker exec -it guardian-managed-api-1 python -m guardian.enroll
```

If the container name differs, use the [managed helper](updates.md#operate-the-managed-stack)
and `guardian_managed exec api python -m guardian.enroll`. For native development,
use `PYTHONPATH=src uv run python -m guardian.enroll` in the API working directory with the
same configuration and database.

Enter the code within ten minutes and choose a unique 15–128 character
password. Issuing another code replaces the previous one. An existing
management token can also authorize first setup. The old proxy password
does not become your administrator password. If you are already enrolled,
use **Sign in** or **Forgot password?**.

Choose **Settings → Manage services → Add service**. Enter an authorized public website
or published status source, optionally link devices and save. See
[monitored services](services.md) for supported feeds and limits. Fixture
mode simulates all checks. A failed website check alone cannot establish
a provider outage.

## Operating Guardian

Settings opens in a modal dialog. Save changes before switching sections
or closing it. Press Escape, choose **Close**, or click the backdrop to
return to the dashboard. **Manage services** and **Manage devices** close
the dialog and take you to the corresponding section.

- **General** controls the name and display time. Stored timestamps stay in UTC.
- **Monitoring** and **Devices** control intervals and live checks within
  the host's configured network. Review permissions before enabling probes.
- **Notifications** controls device and service alerts. Test browser permission,
  enable the desired alerts in the tab and leave the dashboard open.
- **Investigations** controls provider, model and budgets. Choose
  [Ollama](ollama.md) to use a laptop on the authorized subnet. OpenAI requires
  explicit consent and a separately provisioned worker key. Never put
  credentials in the model or other display fields.
- **Storage** shows database size, available space and the last recorded
  host snapshot when available. Shortening retention allows the worker to
  delete older data on its next maintenance pass.
- **System** shows collector health, build, recent administrator actions and
  the last status exported by the updater. Check its timestamp. It does
  not verify timer activity or snapshot integrity.
- **Security** changes the password. Sessions expire after eight hours or
  an API restart. Changing or recovering the password ends other sessions.
  Use **Sign out** on shared devices. **Forgot password?** requires the
  same terminal command with `--recover` appended. Up to eight credential
  attempts per minute are allowed across the appliance.

Sensitive changes require the current password. Reopen Settings if another
tab saved changes. SQLite stores differences from the host configuration.
The API reads them on request and the worker refreshes between checks.
When the interface, subnet, gateway or resolver changes, discovery, target
and active probe overrides revert to host defaults. Review service destinations
and device associations separately before moving a database to another network.
Work already in progress can finish. Mode, interface, subnet, gateway,
resolver, credentials, updates and backup operations remain host-managed.

Existing management tokens still authorize service, device and investigation
actions on loopback independently of password changes. The LAN proxy strips bearer credentials. Remove unused tokens from the
API environment and recreate the API when retiring that access. Protect
backups as sensitive data. Restoring a snapshot also restores settings,
the password verifier and any code digest within its original validity
window. Review permissions and credentials after a restore.
