# foret-homelab

🇫🇷 [Version française](README.md)

A Python MCP server that lets Claude **read the state of a homelab and run safe actions**. It runs **on a Windows desktop PC**, launched by Claude Desktop, and reaches the servers (here two example machines, `serveur-1` and `serveur-2`) **over SSH with your usual key**. Nothing is exposed to the Internet.

This repository also ships **foret-atelier**, a second MCP server for video editing (clips, music): see [Editing studio](#editing-studio-foret-atelier).

## Tools

| Tool | Type | Purpose |
| --- | --- | --- |
| `etat_homelab` | read | One-call dashboard: machines, load, RAM, disks, RAID, unhealthy containers, age of the last backup |
| `journaux_conteneur` | read | Tail of a container's logs (repeated lines grouped, secrets masked) |
| `sante_disques` | read | SMART summary (SAS and SATA) of the declared disks |
| `sauvegardes` | read | Latest Restic snapshots |
| `exposition_tailscale` | read | What Tailscale Serve / Funnel publishes on serveur-2 |
| `inspecter` | read (local mode) | Disks (`lsblk`), mounts and fstab, network, ports, services, system, failures, updates, containers (with RAM), firewall, Samba, OpenMediaVault, shares; no sudo |
| `journal_service` | read (local mode) | Tail of a systemd service's journal (smbd, tailscaled, fail2ban…) |
| `lister_actions` | read | Available actions, and action history with `historique=N` (one line each; `complet=true` adds the commands) |
| `reveiller` | action | Wake-on-LAN for **serveur-1 and serveur-2** (`tous` for both) |
| `redemarrer_conteneur` | action | Allow-listed containers only |
| `lancer_sauvegarde` | action | Restic backup command set in the config |
| `lancer_action` | action | Predefined actions (e.g. `remonter-nfs-restic`) |
| `commande_admin` | admin, off by default | Free-form shell command, run **only after you click "Yes" in a window on the PC** (see Administration) |

Outputs are deliberately short (one line per machine, nothing when all is fine) to use few tokens, with a single SSH connection per machine and per tool. Tool names and outputs are in French.

Apart from `commande_admin`, deliberately **missing**: shutdown, free-form commands, deletion. Every action is logged in `%LOCALAPPDATA%\foret-homelab\audit.log`.

`demander_qwen` (read, off by default): a local model on the PC reads a large file, or searches a folder, and Claude only gets the answer. Enable it with an `[ia_locale]` section (see `config.example.toml`). Only the listed folders and the Obsidian vault are readable, and the model must run on the same machine; its answer is still sent to Claude. `brut=true` with a `filtre` returns the matching lines as they are, without the model.

## Security
- Nothing is published: only Claude Desktop on your PC starts the server (stdio transport).
- Commands are fixed argument lists, never free shell; recognised secrets (`COUCHDB_PASSWORD=`, `"api_key": "…"`, `Bearer`, passwords in URLs, GitHub and Tailscale tokens, private keys, private messaging addresses) are masked in outputs. This is a safety net, not a guarantee.
- Commands that need `sudo` (SMART, NFS mount, Funnel status) use `sudo -n`: install the `deploy/sudoers-homelab` rule, limited to those 3 exact commands.
- The MCP uses your SSH key, so technically it could do anything you can do over SSH, but the code only runs the commands listed here.
- `commande_admin` only exists in stdio mode and only with `[admin] actif = true`: every command opens a window on your screen (machine, user, reason, full command), default button "No", automatic refusal after the timeout. Never in public HTTP mode.

## Installation (Windows PC)

### 1. Requirements
- Python 3.11 or later with the `py` launcher.
- Windows' SSH client and a key that logs in **without a password** to each server. A passphrase-protected key only works if the Windows SSH agent holds it (see Troubleshooting).
- The MAC addresses of the servers: `ip -br link` on each (line of the connected network card, state `UP`).

### 2. sudo rule (on each server)
From **PowerShell on the PC**, in the extracted folder:
```powershell
scp .\deploy\sudoers-homelab user@192.168.1.10:~/
scp .\deploy\sudoers-homelab user@192.168.1.11:~/
```
Then **over SSH on each server**:
```bash
sed -i "s/UTILISATEUR/$USER/" ~/sudoers-homelab
sudo visudo -cf ~/sudoers-homelab
sudo install -m 0440 ~/sudoers-homelab /etc/sudoers.d/foret-homelab
rm ~/sudoers-homelab
```
(Replace `user` and the IP addresses with your own user and servers.)

### 3. Install and connect to Claude (PowerShell on the PC, no admin)
```powershell
cd $HOME\Downloads\foret-homelab
powershell -ExecutionPolicy Bypass -File .\installer.ps1
```
The script:
1. checks Python and closes Claude if it is running (asks first);
2. installs both MCP servers into `%LOCALAPPDATA%\foret-homelab\venv` (`-SansAtelier` for the homelab only);
3. creates `atelier.toml`, then `config.toml` and opens it in Notepad: fill in the MAC addresses (and the gateway IP, or delete its block), save, close, then press Enter;
4. tests the studio, then SSH to each running server;
5. backs up Claude's config and adds `foret-homelab` and `foret-atelier` to it (Microsoft Store version: `%LOCALAPPDATA%\Claude-Data\claude_pzs8sxrjxfjjc\claude_desktop_config.json`).

Reopen Claude: the tools appear in conversations linked to the PC.

### Updating
Run `installer.ps1` from the new version: your configs are kept, and Claude is closed before installing (otherwise pip fails with `WinError 32`).

## Administration (commands approved on screen)
For bigger jobs (installing OpenMediaVault, mounting disks…), Claude can propose free-form commands that you approve one by one.

1. On each server, over SSH (sudo password asked once):
   ```sh
   sed -i "s/UTILISATEUR/$USER/" deploy/sudoers-admin
   sudo visudo -cf deploy/sudoers-admin && sudo install -m 0440 deploy/sudoers-admin /etc/sudoers.d/homelab-admin
   ```
   This gives the SSH account passwordless `sudo`, making it root-equivalent: install it only for the duration of a job, then remove it: `sudo rm /etc/sudoers.d/homelab-admin`.
2. Append to `config.toml`:
   ```toml
   [admin]
   actif = true
   machines = ["serveur-1", "serveur-2"]
   # delai_validation_s = 180
   ```
3. Restart Claude Desktop. Each `commande_admin` call opens a "foret-homelab : commande sur serveur-2" window: **Yes** runs it, **No** or the timeout refuses. Everything, command included, goes to `audit.log`.

For a long install that may drop the network (OpenMediaVault script), run the command in the background (`nohup … > /root/journal.log 2>&1 &`) and follow the log.

## Editing studio (`foret-atelier`)
What Claude lacks when editing with the MCP servers built into FilmCraft and EffectCraft ([artcraft-claude-mcp](https://github.com/ForetSereine/artcraft-claude-mcp)): finding the right clips, seeing them, and measuring the music.

| Tool | Type | Purpose |
| --- | --- | --- |
| `etat_atelier` | read | Drives, FilmCraft and EffectCraft ports, ffmpeg, free space, power plan, automatic sorter |
| `chercher_clips` | read | Clip or music library, with ready-to-import paths |
| `infos_medias` | read | Duration, size, frame rate, codec, and suggested speed in the sequence (240 fps → 25 % at 60 fps) |
| `planche` | read | Contact sheet of a clip: one image, 1 to 20 thumbnails, with their timestamps |
| `plans` | read | Splits a scene pack into shots |
| `analyser_musique` | read | Tempo, first beat, drops, silences, bass-less passages, energy, beat list for markers |
| `ranger_clips` | action | Moves clips inside the library; never overwrites or deletes, dry run by default |

Settings live in `%LOCALAPPDATA%\foret-homelab\atelier.toml`. Only the declared folders are read, and `ranger_clips` cannot leave the `clips` folder. ffmpeg is required (`winget install Gyan.FFmpeg`).

## Troubleshooting
- **SSH test "Permission denied" or "Host key verification failed"**: log in once by hand with the exact IP from the config, accept the fingerprint, then rerun `installer.ps1`.
- **Passphrase-protected key**: in an **administrator** PowerShell, `Set-Service ssh-agent -StartupType Automatic` then `Start-Service ssh-agent`; then, in a normal PowerShell, `ssh-add`.
- **`sudo: a password is required`** in a tool: the step 2 rule is missing on that server.
- **`permission denied … docker.sock`**: the SSH user is not in the docker group (`sudo usermod -aG docker <user>`, then log in again).
- **Wake-on-LAN does nothing**: check the MAC, that Wake-on-LAN is enabled in the BIOS or iDRAC, and keep a subnet broadcast such as `192.168.1.255` (with VMware or Tailscale adapters, Windows may send `255.255.255.255` out of the wrong card).
- **Tools missing in Claude**: Claude was still running during the change. `Stop-Process -Name claude -Force`, then reopen it. Logs: `%LOCALAPPDATA%\Claude\logs\mcp*.log`.
- **Restic**: if the backup container holds the repository and password in its environment, `docker exec app-backup-1 restic snapshots --json` works, and `lancer_sauvegarde` can simply restart `app-backup-1`, which backs up on every start.

## Adding an action
In `config.toml`:
```toml
[[actions]]
nom = "my-action"
description = "What it does"
machine = "serveur-2"
commandes = [["docker", "restart", "web-web-1"]]
```
Then close and reopen Claude. If a command needs `sudo`, also add it, with its exact arguments, to `/etc/sudoers.d/foret-homelab` on that server.

## Option: public HTTP mode on a server
The code keeps a `foret-homelab serve` mode (OAuth with password + TOTP, published on a `/homelab` path of Tailscale Funnel) to use the MCP from a phone or claude.ai without the PC. Files are in `deploy/mode-http/`. It is not installed by default.

## Tests (development)
```bash
pip install -e '.[test]'
python -m pytest -q tests
```
70 tests: local stdio mode, one SSH connection per tool, server powered off, full OAuth flow of the HTTP mode, tools, secret masking, allow-list, Wake-on-LAN, admin command approval, local AI (simulated Lemonade). System commands are simulated with fake `ssh`, `docker`, `smartctl`, `sudo` and `tailscale`.
