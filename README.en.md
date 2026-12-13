# foret-homelab

🇫🇷 [Version française](README.md)

A Python MCP server that lets Claude **read the state of a homelab and run safe actions**. It runs **on a Windows desktop PC**, launched by Claude Desktop, and reaches the servers (here two Dell PowerEdge R340, `dell-1` and `dell-2`) **over SSH with your usual key**. Nothing is exposed to the Internet.

## Tools

| Tool | Type | Purpose |
| --- | --- | --- |
| `etat_homelab` | read | One-call dashboard: machines, load, RAM, disks, RAID, unhealthy containers, age of the last backup |
| `journaux_conteneur` | read | Tail of a container's logs (repeated lines grouped, secrets masked) |
| `sante_disques` | read | SMART summary (SAS and SATA) of the declared disks |
| `sauvegardes` | read | Latest Restic snapshots of the AIsidian vault |
| `exposition_tailscale` | read | What Tailscale Serve / Funnel publishes on dell-2 |
| `lister_actions` | read | Available actions, and action history with `historique=N` |
| `reveiller` | action | Wake-on-LAN for **dell-1 and dell-2** |
| `redemarrer_conteneur` | action | Allow-listed containers only |
| `lancer_sauvegarde` | action | Restic backup command set in the config |
| `lancer_action` | action | Predefined actions (e.g. `remonter-nfs-restic`) |

Outputs are deliberately short (one line per machine, nothing when all is fine) to use few tokens, with a single SSH connection per machine and per tool. Tool names and outputs are in French.

Deliberately **missing**: shutdown, free-form commands, deletion. Every action is logged in `%LOCALAPPDATA%\foret-homelab\audit.log`.

## Security
- Nothing is published: only Claude Desktop on your PC starts the server (stdio transport).
- Commands are fixed argument lists, never free shell; recognised secrets (`password=`, `token:`, `Bearer`, SimpleX addresses) are masked in outputs.
- Commands that need `sudo` (SMART, NFS mount, Funnel status) use `sudo -n`: install the `deploy/sudoers-foret` rule, limited to those 3 exact commands.
- The MCP uses your SSH key, so technically it could do anything you can do over SSH, but the code only runs the commands listed here.

## Installation (Windows PC)

### 1. Requirements
- Python 3.11 or later with the `py` launcher.
- Windows' SSH client and a key that logs in **without a password** to each server. A passphrase-protected key only works if the Windows SSH agent holds it (see Troubleshooting).
- The MAC addresses of the servers: `ip -br link` on each (line of the connected network card, state `UP`).

### 2. sudo rule (on each server)
From **PowerShell on the PC**, in the extracted folder:
```powershell
scp .\deploy\sudoers-foret foret@192.168.0.230:~/
scp .\deploy\sudoers-foret foret@192.168.0.231:~/
```
Then **over SSH on each server**:
```bash
sudo visudo -cf ~/sudoers-foret
sudo install -m 0440 ~/sudoers-foret /etc/sudoers.d/foret-homelab
rm ~/sudoers-foret
```
(Replace `foret` and the IP addresses with your own user and servers.)

### 3. Install and connect to Claude (PowerShell on the PC, no admin)
```powershell
cd $HOME\Downloads\foret-homelab
powershell -ExecutionPolicy Bypass -File .\installer.ps1
```
The script:
1. checks Python;
2. installs the MCP into `%LOCALAPPDATA%\foret-homelab\venv`;
3. creates `config.toml` and opens it in Notepad: fill in the MAC addresses (and the gateway IP, or delete its block), save, close, then press Enter;
4. tests SSH to each running server;
5. closes Claude if it is running (asks first), backs up its config and adds `foret-homelab` to it (Microsoft Store version: `%LOCALAPPDATA%\Claude-Data\claude_pzs8sxrjxfjjc\claude_desktop_config.json`).

Reopen Claude: the `foret-homelab` tools appear in conversations linked to the PC.

### Updating
Run `installer.ps1` from the new version: your config is kept.

## Troubleshooting
- **SSH test "Permission denied" or "Host key verification failed"**: log in once by hand with the exact IP from the config, accept the fingerprint, then rerun `installer.ps1`.
- **Passphrase-protected key**: in an **administrator** PowerShell, `Set-Service ssh-agent -StartupType Automatic` then `Start-Service ssh-agent`; then, in a normal PowerShell, `ssh-add`.
- **`sudo: a password is required`** in a tool: the step 2 rule is missing on that server.
- **`permission denied … docker.sock`**: the SSH user is not in the docker group (`sudo usermod -aG docker <user>`, then log in again).
- **Wake-on-LAN does nothing**: check the MAC, that Wake-on-LAN is enabled in the BIOS or iDRAC, and keep a subnet broadcast such as `192.168.0.255` (with VMware or Tailscale adapters, Windows may send `255.255.255.255` out of the wrong card).
- **Tools missing in Claude**: Claude was still running during the change. `Stop-Process -Name claude -Force`, then reopen it. Logs: `%LOCALAPPDATA%\Claude\logs\mcp*.log`.
- **Restic**: with the AIsidian stack, `docker exec aisidian-backup-1 restic snapshots --json` works, and `lancer_sauvegarde` can simply restart `aisidian-backup-1`, which backs up on every start.

## Adding an action
In `config.toml`:
```toml
[[actions]]
nom = "my-action"
description = "What it does"
machine = "dell-2"
commandes = [["docker", "restart", "planque-planque-1"]]
```
Then close and reopen Claude. If a command needs `sudo`, also add it, with its exact arguments, to `/etc/sudoers.d/foret-homelab` on that server.

## Option: public HTTP mode on a server
The code keeps a `foret-homelab serve` mode (OAuth with password + TOTP, published on a `/homelab` path of Tailscale Funnel) to use the MCP from a phone or claude.ai without the PC. Files are in `deploy/mode-http-dell2/`. It is not installed by default.

## Tests (development)
```bash
pip install -e '.[test]'
python -m pytest -q tests
```
7 tests: local stdio mode, one SSH connection per tool, server powered off, full OAuth flow of the HTTP mode, tools, secret masking, allow-list, Wake-on-LAN. System commands are simulated with fake `ssh`, `docker`, `smartctl`, `sudo` and `tailscale`.
