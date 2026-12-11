# Updates from the app

From v0.10 you can have pending updates installed right from QuietBoard. Under **Updates**, tap “Install security
updates”, “Install all updates” or “Reboot” on a host and confirm with a passkey or an authenticator app.

## How it works

QuietBoard **does not send commands** to your hosts.

1. You create a request in the app. You confirm it with a second factor (see
   [Accounts](../accounts.md#second-factor)).
2. Every 5 minutes the host asks, using its own report token, whether something is waiting for it
   (`qb-remote.timer`).
3. It only runs one of four built-in actions, and only if that action is allowed in its `/etc/hc.conf`.
4. While it works, the progress is shown at the top of **Updates** and in the overview: first how many packages are
   downloaded, then how far the installation is and which package is being handled.
5. The result and its log appear under **Updates**. You also get a notification through your channels.

If QuietBoard itself is taken over, an attacker can at most trigger updates from your configured package sources,
a reboot where you allowed it, and replacing the QuietBoard scripts with a genuine, signed version. They cannot run their own code or enable hosts.

| Action | What the host does |
| --- | --- |
| Security updates | Installs exactly the packages listed as “Security” under Updates (`apt-get install --only-upgrade`). |
| All updates | `apt-get dist-upgrade`. Docker packages stay unchanged unless you allow them (see below). Mailcow is never touched. |
| Reboot | Reports “done” and reboots one minute later. After booting it sends a fresh update report right away. The button appears when the host reports “reboot required” (e.g. after a kernel update). |
| Host scripts | Replaces `hc`, `updates-report` and `qb-remote` with the version from your QuietBoard, but only with a valid signature (see [below](#updating-the-host-scripts)). |

Configuration files stay as they are (on conflicts the existing version wins). `needrestart` does not restart
services automatically.

A request that the host does not pick up within an hour expires. A host that was switched off should not update
by surprise days later. Each host has at most one open request. You can withdraw it as long as the host has not
started it.

## Allowing it on the host

By default nothing is allowed, and the host does not even ask. You allow it on the host itself.

**Host connected with v0.10 or later** (as root or with sudo):

```bash
qb-remote --allow security
```

| Command | Effect |
| --- | --- |
| `qb-remote --allow security` | security updates only |
| `qb-remote --allow all` | all updates |
| `qb-remote --allow no` | switch updates off again |
| `qb-remote --reboot` / `--no-reboot` | allow reboots from the app or not. The command itself does not reboot anything. |
| `qb-remote --docker` / `--no-docker` | include Docker packages in “All updates” or not. This restarts all containers. |
| `qb-remote --scripts` / `--no-scripts` | update the host scripts from the app or not |
| `qb-remote --status` | shows what is allowed and the last runs |

You can combine them, e.g. `qb-remote --allow all --reboot --docker`. The app learns about the change right away. The
current setting and the matching commands to copy are in the app under **Hosts** (tap a host) and **Updates**, at
“What the app may do on this host”.

**Older host:** run the command from “Add host” on the host again (see “New host”), or use the package as when
switching to v0.9, as root:

```bash
bash upgrade-host.sh --apply --register --remote=security
```

| Option | Effect |
| --- | --- |
| `--remote=security` | security updates only |
| `--remote=all` | security updates and all updates |
| `--remote=no` | switch off again |
| `--remote-reboot` | also allow reboots |
| `--remote-scripts` | update the host scripts from the app in future |
| `--remote-docker` | include Docker packages in “all updates” (restarts all containers) |

**New host:** put the values before `bash` in the command from “Add host”:
`… /api/install/host.sh | QB_REMOTE_UPDATE=security bash`

**By hand** in `/etc/hc.conf`. Afterwards run `updates-report` once so the app learns the setting:

```ini
QB_REMOTE_UPDATE=security   # no | security | all
QB_REMOTE_REBOOT=no         # no | yes
QB_REMOTE_DOCKER=no         # no | yes
QB_REMOTE_SCRIPTS=no        # no | yes
```

Remote updates need the host's **own report token** (`qbh_…`, from v0.9). With the shared ingest token the host
does not fetch requests.

## Updating the host scripts

From v0.10.2 every host reports the version of its QuietBoard scripts. If your server brings newer ones, the host is listed
under **Updates → Host scripts**. There you update it with a button, or all hosts at once with one confirmation. Agent, apt
hook and security updates are not touched.

**Once by hand:** hosts with older scripts do not know this action yet. The app shows the command for it at the host
(`upgrade-host.sh --apply --remote-scripts`). On newer hosts `qb-remote --scripts` is enough.

**Why a signature?** The scripts run as root. So the host does not trust the server that delivers them, but the signature
of the QuietBoard project:

1. It loads the list of scripts with version and checksums and verifies its signature with the public key in
   `/usr/local/share/quietboard/release-signers`. That key has been on the host since it was set up.
2. It checks every file against its checksum. It refuses a version older than the installed one.
3. It replaces the files and tests the new version. If the test fails, it restores the old one.

The previous version is then in `/var/lib/quietboard-remote/scripts-alt/`. Your own changes to the scripts are lost, as with
`upgrade-host.sh`. The host needs `ssh-keygen` (package `openssh-client`).

## Recommendation

- **Proxmox VE and PBS:** `security` only. Do larger updates by hand in a maintenance window.
- **Docker hosts:** `all` without `--docker`. Docker updates are better started deliberately. If QuietBoard itself runs on
  the host, the app is briefly unavailable; the host reports the result once it is back.
- **Reboot:** only allow it where a short outage does not matter.

## Checking and troubleshooting

```bash
qb-remote --status                      # setting and last runs
systemctl list-timers qb-remote.timer   # when the host asks next
tail -50 /var/log/quietboard-remote.log
```

| In the app | Meaning |
| --- | --- |
| not picked up | The host did not ask within an hour. It is off, the timer is off, the setting is `no`, or it uses the shared token. |
| refused | The host does not allow the action (any more). The app knows the setting from the last update report. |
| failed: “Signatur ungültig” (invalid signature) | The scripts on the server do not come from a genuine release. The host changed nothing. Check where your QuietBoard image comes from. |
| failed | apt ended with an error. The log is in the entry under Updates → log. |
