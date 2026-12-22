# foret-homelab

🇬🇧 [English version](README.en.md)

Serveur MCP en Python qui permet à Claude de **lire l'état du homelab et de lancer des actions sûres**. Il tourne **sur le PC fixe sous Windows**, lancé par Claude Desktop (comme Craft Anything), et passe par **SSH avec ta clé habituelle** vers serveur-1 et serveur-2. Il n'expose rien sur Internet.

Le dépôt contient aussi **foret-atelier**, un second serveur MCP pour le montage vidéo (clips, musique) : voir [Atelier de montage](#atelier-de-montage-foret-atelier).

## Ce qu'il sait faire

| Outil | Type | Rôle |
| --- | --- | --- |
| `etat_homelab` | lecture | Tableau de bord en un appel : machines, charge, RAM, disques, RAID, conteneurs à problème, âge de la dernière sauvegarde |
| `journaux_conteneur` | lecture | Fin du journal d'un conteneur (lignes répétées regroupées, secrets masqués) |
| `sante_disques` | lecture | Résumé SMART (SAS et SATA) des disques déclarés |
| `sauvegardes` | lecture | Derniers instantanés Restic |
| `exposition_tailscale` | lecture | Ce que Serve et Funnel publient sur serveur-2 |
| `inspecter` | lecture (mode local) | Disques (`lsblk`), montages et fstab, réseau, ports, services, système, pannes, mises à jour, conteneurs (RAM comprise), pare-feu, Samba, OpenMediaVault, partages ; sans sudo |
| `journal_service` | lecture (mode local) | Fin du journal systemd d'un service (smbd, tailscaled, fail2ban…) |
| `lister_actions` | lecture | Actions possibles, et historique des actions avec `historique=N` (une ligne chacune ; `complet=true` ajoute les commandes) |
| `reveiller` | action | Wake-on-LAN de **serveur-1 et serveur-2** (`tous` pour les deux) |
| `redemarrer_conteneur` | action | Seulement les conteneurs de la liste blanche |
| `lancer_sauvegarde` | action | Commande Restic fixée dans la config |
| `lancer_action` | action | Actions prédéfinies (ex. `remonter-nfs-restic`) |
| `commande_admin` | admin, désactivé par défaut | Commande shell libre, exécutée **seulement après ton « Oui » dans une fenêtre sur le PC** (voir Administration) |
| `demander_qwen` | lecture, désactivé par défaut | L'IA locale du PC lit un gros fichier (ou cherche dans un dossier) et Claude ne reçoit que la réponse (voir IA locale) |

Les sorties sont volontairement courtes (une ligne par machine, rien quand tout va bien) pour consommer peu de tokens : une seule connexion SSH par machine et par outil.

Hors `commande_admin`, volontairement **absent** : extinction, commandes libres, suppression. Chaque action est journalisée dans `%LOCALAPPDATA%\foret-homelab\audit.log`.

## Sécurité
- Rien n'est publié : seul Claude Desktop sur ton PC lance le serveur (transport stdio).
- Les commandes sont des listes fixes, jamais du shell libre ; les secrets reconnus (`COUCHDB_PASSWORD=`, `"api_key": "…"`, `Bearer`, mots de passe dans une URL, jetons GitHub et Tailscale, clés privées, adresses de messagerie privée) sont masqués dans les sorties. C'est un filet, pas une garantie : ne pas afficher exprès un fichier de secrets.
- Les commandes qui demandent `sudo` (SMART, montage NFS, état de Funnel) passent par `sudo -n` : il faut la règle `deploy/sudoers-homelab`, limitée à ces 3 commandes exactes.
- Le MCP utilise ta clé SSH : il peut donc techniquement faire ce que tu peux faire en SSH, mais le code ne lance que les commandes listées ici.
- `commande_admin` n'existe qu'en mode stdio et seulement si `[admin] actif = true` : chaque commande ouvre une fenêtre sur ton écran (machine, utilisateur, raison, commande complète), bouton par défaut « Non », refus automatique au bout du délai. Jamais en mode HTTP public.

## Installation (PC fixe sous Windows)

### 1. Prérequis
- Python 3.11 ou plus avec le lanceur `py` (déjà installé via Python Install Manager).
- Le client SSH de Windows et ta clé qui se connecte **sans mot de passe** à `utilisateur@192.168.1.10` et `utilisateur@192.168.1.11`. Une clé protégée par phrase secrète ne marche que si l'agent SSH de Windows la garde en mémoire (voir Dépannage).
- Les adresses MAC de serveur-1 et serveur-2 : sur chaque serveur, `ip -br link` (ligne de la carte réseau branchée, état `UP`).

### 2. Règle sudo (sur serveur-1 et sur serveur-2)
Depuis **PowerShell sur le PC**, dans le dossier décompressé :
```powershell
scp .\deploy\sudoers-homelab utilisateur@192.168.1.10:~/
scp .\deploy\sudoers-homelab utilisateur@192.168.1.11:~/
```
Puis en **SSH sur chaque serveur** :
```bash
sed -i "s/UTILISATEUR/$USER/" ~/sudoers-homelab
sudo visudo -cf ~/sudoers-homelab
sudo install -m 0440 ~/sudoers-homelab /etc/sudoers.d/foret-homelab
rm ~/sudoers-homelab
```

Facultatif, pour que `journal_service` et `inspecter pannes` voient tous les journaux système : `sudo usermod -aG systemd-journal $USER`, puis se reconnecter.

### 3. Installer et brancher à Claude (PowerShell sur le PC, sans admin)
```powershell
cd $HOME\Downloads\foret-homelab
powershell -ExecutionPolicy Bypass -File .\installer.ps1
```
Le script :
1. vérifie Python et ferme Claude s'il tourne (il demande avant) ;
2. installe les deux MCP dans `%LOCALAPPDATA%\foret-homelab\venv` (`-SansAtelier` pour s'en tenir au homelab) ;
3. crée `atelier.toml`, puis `config.toml` et l'ouvre dans le Bloc-notes : remplace les deux adresses MAC (et l'IP de la passerelle, ou supprime son bloc), enregistre, ferme ;
4. teste l'atelier, puis SSH vers chaque serveur allumé ;
5. sauvegarde la config de Claude et y ajoute `foret-homelab` et `foret-atelier` (version Store : `%LOCALAPPDATA%\Claude-Data\claude_pzs8sxrjxfjjc\claude_desktop_config.json`).

Rouvre Claude : les outils apparaissent dans les conversations reliées au PC.

### Mettre à jour plus tard
Relancer `installer.ps1` depuis la nouvelle version : les configs sont gardées et Claude est fermé avant l'installation (sinon pip échoue avec `WinError 32`).

## Administration (commandes validées à l'écran)
Pour les gros chantiers (installer OpenMediaVault, monter des disques…), Claude peut proposer des commandes libres que tu valides une par une.

1. Sur chaque serveur concerné, en SSH (mot de passe sudo demandé une fois) :
   ```sh
   sed -i "s/UTILISATEUR/$USER/" deploy/sudoers-admin
   sudo visudo -cf deploy/sudoers-admin && sudo install -m 0440 deploy/sudoers-admin /etc/sudoers.d/homelab-admin
   ```
   Cette règle donne `sudo` sans mot de passe au compte SSH, qui devient équivalent root : à n'installer que pour la durée d'un chantier. Pour la retirer ensuite : `sudo rm /etc/sudoers.d/homelab-admin`.
2. Ajoute à la fin de `config.toml` :
   ```toml
   [admin]
   actif = true
   machines = ["serveur-1", "serveur-2"]
   # delai_validation_s = 180   # refus automatique au bout de ce délai (15 à 900 s)
   ```
3. Redémarre Claude Desktop. Chaque appel de `commande_admin` ouvre une fenêtre « foret-homelab : commande sur serveur-2 » : **Oui** exécute, **Non** ou le délai refuse. Tout est dans `audit.log`, commande comprise.

Pour une installation longue qui peut couper le réseau (script OpenMediaVault), la commande doit tourner en arrière-plan (`nohup … > /root/journal.log 2>&1 &`), puis être suivie en relisant le journal.

## IA locale (`demander_qwen`)
Claude fait lire un gros journal ou des notes par un modèle local servi par Lemonade, et ne reçoit que la réponse : le texte ne consomme pas ses tokens.

Ajoute à la fin de `config.toml`, puis redémarre Claude Desktop :
```toml
[ia_locale]
actif = true
modele = "Qwen3-8B"              # nom ou partie du nom dans Lemonade
contexte_tokens = 16384          # même valeur que dans Lemonade
dossiers = ["~/Downloads"]       # seuls dossiers lisibles, avec le vault
vault = "auto"                   # vault Obsidian détecté ; "" pour ne pas le donner
```
- `fichier` : un chemin, ou `vault/…`. Un dossier **avec** `filtre` (regex) cherche dans le contenu des fichiers texte ; **sans** filtre, seuls les noms de fichiers sont lus.
- `brut=true` avec un `filtre` renvoie les lignes trouvées telles quelles, sans le modèle : pour un passage exact, ou si Lemonade est éteint.
- Un texte trop long pour le contexte est lu par morceaux, puis synthétisé. Au-delà de 45 s, l'outil rend un numéro de tâche à rappeler.
- Lecture seule, mode stdio seulement. Refusés : ce qui sort des dossiers autorisés (liens symboliques compris), les chemins réseau, les dossiers et fichiers cachés, les clés (`id_*`, `.pem`, `.kdbx`…).
- L'adresse de l'IA doit être sur cette machine : le texte ne quitte pas le PC, **mais la réponse, elle, part chez Claude**. Ne liste pas de dossier dont même un résumé doit rester privé.
- `foret-homelab verifier` teste les dossiers, le vault et le modèle.

## Atelier de montage (`foret-atelier`)
Ce qui manque à Claude pour monter avec les MCP intégrés de FilmCraft et EffectCraft ([artcraft-claude-mcp](https://github.com/ForetSereine/artcraft-claude-mcp)) : trouver les bons clips, les voir, et mesurer la musique.

| Outil | Type | Rôle |
| --- | --- | --- |
| `etat_atelier` | lecture | Lecteurs `X:` et `Y:`, ports de FilmCraft et EffectCraft, ffmpeg, place libre, plan d'alimentation, tri automatique |
| `chercher_clips` | lecture | Bibliothèque de clips ou de musique, avec les chemins prêts à importer |
| `infos_medias` | lecture | Durée, taille, images par seconde, codec, et vitesse conseillée dans la séquence (240 i/s → 25 % en 60 i/s) |
| `planche` | lecture | Planche-contact d'un clip : une image, 1 à 20 vignettes, avec leurs instants |
| `plans` | lecture | Découpe un pack en plans (changements d'image) |
| `analyser_musique` | lecture | Tempo, premier temps, drops, silences, passages sans basses, énergie, liste des temps pour les marqueurs |
| `ranger_clips` | action | Déplace des clips dans la bibliothèque ; n'écrase rien, ne supprime rien, simulation par défaut |

Réglages dans `%LOCALAPPDATA%\foret-homelab\atelier.toml`. Seuls les dossiers déclarés sont lus, et `ranger_clips` ne sort pas du dossier `clips`. Déplacements journalisés dans `atelier.log`. ffmpeg est nécessaire (`winget install Gyan.FFmpeg`).

Le tempo est mesuré, pas entendu : un morceau à 175 BPM peut ressortir à 87,5, et les deux comptes sont donnés.

## Dépannage
- **Test SSH « Permission denied » ou « Host key verification failed »** : te connecter une fois à la main, avec l'adresse IP exacte de la config (`ssh utilisateur@192.168.1.10`), accepter l'empreinte, puis relancer `installer.ps1`.
- **Clé avec phrase secrète** : PowerShell **administrateur**, `Set-Service ssh-agent -StartupType Automatic`, puis `Start-Service ssh-agent`. Ensuite, en PowerShell normal : `ssh-add`.
- **`sudo: a password is required`** dans un outil : la règle de l'étape 2 manque sur ce serveur.
- **`permission denied … docker.sock`** : le compte SSH n'est pas dans le groupe docker (`sudo usermod -aG docker $USER`, puis se reconnecter).
- **Le réveil ne marche pas** : vérifier la MAC, que le Wake-on-LAN est activé dans le BIOS ou l'iDRAC, et garder `broadcast = "192.168.1.255"`.
- **Outils absents dans Claude** : Claude tournait encore pendant la modification. `Stop-Process -Name claude -Force`, puis rouvrir. Journaux : `%LOCALAPPDATA%\Claude\logs\mcp*.log`.
- **Restic** : si le conteneur de sauvegarde a le dépôt et le mot de passe dans son environnement, `docker exec app-backup-1 restic snapshots --json` fonctionne, et `lancer_sauvegarde` peut simplement redémarrer `app-backup-1`, qui sauvegarde à chaque démarrage.

## Ajouter une action
Dans `config.toml` :
```toml
[[actions]]
nom = "mon-action"
description = "Ce que ça fait"
machine = "serveur-2"
commandes = [["docker", "restart", "web-web-1"]]
```
Puis fermer et rouvrir Claude. Si une commande demande `sudo`, l'ajouter aussi, avec ses arguments exacts, dans `/etc/sudoers.d/foret-homelab` du serveur.

## Option : mode HTTP public sur serveur-2
Le code garde un mode `foret-homelab serve` (OAuth mot de passe + TOTP, publié sur le chemin `/homelab` du Funnel) pour utiliser le MCP depuis le téléphone ou claude.ai sans le PC. Les fichiers sont dans `deploy/mode-http/`. Il n'est pas installé par défaut.

## Tests (développement)
```bash
pip install -e '.[test]'
python -m pytest -q tests
```
70 tests : mode local stdio, une seule connexion SSH par outil, serveur-2 éteint, flux OAuth complet du mode HTTP, outils, masquage des secrets, liste blanche, Wake-on-LAN, validation des commandes admin, IA locale (Lemonade simulé). Les commandes système sont simulées par de faux `ssh`, `docker`, `smartctl`, `sudo` et `tailscale`.
