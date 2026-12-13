# foret-homelab

🇬🇧 [English version](README.en.md)

Serveur MCP en Python qui permet à Claude de **lire l'état du homelab et de lancer des actions sûres**. Il tourne **sur le PC fixe sous Windows**, lancé par Claude Desktop (comme Craft Anything), et passe par **SSH avec ta clé habituelle** vers dell-1 et dell-2. Il n'expose rien sur Internet.

## Ce qu'il sait faire

| Outil | Type | Rôle |
| --- | --- | --- |
| `etat_homelab` | lecture | Tableau de bord en un appel : machines, charge, RAM, disques, RAID, conteneurs à problème, âge de la dernière sauvegarde |
| `journaux_conteneur` | lecture | Fin du journal d'un conteneur (lignes répétées regroupées, secrets masqués) |
| `sante_disques` | lecture | Résumé SMART (SAS et SATA) des disques déclarés |
| `sauvegardes` | lecture | Derniers instantanés Restic d'AIsidian |
| `exposition_tailscale` | lecture | Ce que Serve et Funnel publient sur dell-2 |
| `lister_actions` | lecture | Actions possibles, et historique des actions avec `historique=N` |
| `reveiller` | action | Wake-on-LAN de **dell-1 et dell-2** |
| `redemarrer_conteneur` | action | Seulement les conteneurs de la liste blanche |
| `lancer_sauvegarde` | action | Commande Restic fixée dans la config |
| `lancer_action` | action | Actions prédéfinies (ex. `remonter-nfs-restic`) |

Les sorties sont volontairement courtes (une ligne par machine, rien quand tout va bien) pour consommer peu de tokens : une seule connexion SSH par machine et par outil.

Volontairement **absent** : extinction, commandes libres, suppression. Chaque action est journalisée dans `%LOCALAPPDATA%\foret-homelab\audit.log`.

## Sécurité
- Rien n'est publié : seul Claude Desktop sur ton PC lance le serveur (transport stdio).
- Les commandes sont des listes fixes, jamais du shell libre ; les secrets reconnus (`password=`, `token:`, `Bearer`, adresses SimpleX) sont masqués dans les sorties.
- Les commandes qui demandent `sudo` (SMART, montage NFS, état de Funnel) passent par `sudo -n` : il faut la règle `deploy/sudoers-foret`, limitée à ces 3 commandes exactes.
- Le MCP utilise ta clé SSH : il peut donc techniquement faire ce que tu peux faire en SSH, mais le code ne lance que les commandes listées ici.

## Installation (PC fixe sous Windows)

### 1. Prérequis
- Python 3.11 ou plus avec le lanceur `py` (déjà installé via Python Install Manager).
- Le client SSH de Windows et ta clé qui se connecte **sans mot de passe** à `foret@192.168.0.230` et `foret@192.168.0.231`. Une clé protégée par phrase secrète ne marche que si l'agent SSH de Windows la garde en mémoire (voir Dépannage).
- Les adresses MAC de dell-1 et dell-2 : sur chaque serveur, `ip -br link` (ligne de la carte réseau branchée, état `UP`).

### 2. Règle sudo (sur dell-1 et sur dell-2)
Depuis **PowerShell sur le PC**, dans le dossier décompressé :
```powershell
scp .\deploy\sudoers-foret foret@192.168.0.230:~/
scp .\deploy\sudoers-foret foret@192.168.0.231:~/
```
Puis en **SSH sur chaque serveur** :
```bash
sudo visudo -cf ~/sudoers-foret
sudo install -m 0440 ~/sudoers-foret /etc/sudoers.d/foret-homelab
rm ~/sudoers-foret
```

### 3. Installer et brancher à Claude (PowerShell sur le PC, sans admin)
```powershell
cd $HOME\Downloads\foret-homelab
powershell -ExecutionPolicy Bypass -File .\installer.ps1
```
Le script :
1. vérifie Python ;
2. installe le MCP dans `%LOCALAPPDATA%\foret-homelab\venv` ;
3. crée `config.toml` et l'ouvre dans le Bloc-notes : remplace les deux adresses MAC (et l'IP de la passerelle, ou supprime son bloc), enregistre, ferme ;
4. teste SSH vers chaque serveur allumé ;
5. ferme Claude s'il tourne (il demande avant), sauvegarde sa config et y ajoute `foret-homelab` (version Store : `%LOCALAPPDATA%\Claude-Data\claude_pzs8sxrjxfjjc\claude_desktop_config.json`).

Rouvre Claude : les outils `foret-homelab` apparaissent dans les conversations reliées au PC.

### Mettre à jour plus tard
Relancer `installer.ps1` depuis la nouvelle version : la config est gardée.

## Dépannage
- **Test SSH « Permission denied » ou « Host key verification failed »** : te connecter une fois à la main, avec l'adresse IP exacte de la config (`ssh foret@192.168.0.230`), accepter l'empreinte, puis relancer `installer.ps1`.
- **Clé avec phrase secrète** : PowerShell **administrateur**, `Set-Service ssh-agent -StartupType Automatic`, puis `Start-Service ssh-agent`. Ensuite, en PowerShell normal : `ssh-add`.
- **`sudo: a password is required`** dans un outil : la règle de l'étape 2 manque sur ce serveur.
- **`permission denied … docker.sock`** : `foret` n'est pas dans le groupe docker sur dell-2 (`sudo usermod -aG docker foret`, puis se reconnecter).
- **Le réveil ne marche pas** : vérifier la MAC, que le Wake-on-LAN est activé dans le BIOS ou l'iDRAC, et garder `broadcast = "192.168.0.255"`.
- **Outils absents dans Claude** : Claude tournait encore pendant la modification. `Stop-Process -Name claude -Force`, puis rouvrir. Journaux : `%LOCALAPPDATA%\Claude\logs\mcp*.log`.
- **Restic** : avec la stack AIsidian, `docker exec aisidian-backup-1 restic snapshots --json` fonctionne, et `lancer_sauvegarde` peut simplement redémarrer `aisidian-backup-1`, qui sauvegarde à chaque démarrage (vérifié le 13 décembre 2026).

## Ajouter une action
Dans `config.toml` :
```toml
[[actions]]
nom = "mon-action"
description = "Ce que ça fait"
machine = "dell-2"
commandes = [["docker", "restart", "planque-planque-1"]]
```
Puis fermer et rouvrir Claude. Si une commande demande `sudo`, l'ajouter aussi, avec ses arguments exacts, dans `/etc/sudoers.d/foret-homelab` du serveur.

## Option : mode HTTP public sur dell-2
Le code garde un mode `foret-homelab serve` (OAuth mot de passe + TOTP, publié sur le chemin `/homelab` du Funnel) pour utiliser le MCP depuis le téléphone ou claude.ai sans le PC. Les fichiers sont dans `deploy/mode-http-dell2/`. Il n'est pas installé par défaut.

## Tests (développement)
```bash
pip install -e '.[test]'
python -m pytest -q tests
```
7 tests : mode local stdio, une seule connexion SSH par outil, dell-2 éteint, flux OAuth complet du mode HTTP, outils, masquage des secrets, liste blanche, Wake-on-LAN. Les commandes système sont simulées par de faux `ssh`, `docker`, `smartctl`, `sudo` et `tailscale`.
